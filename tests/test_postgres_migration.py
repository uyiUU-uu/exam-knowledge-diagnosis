"""JSON→PostgreSQL 迁移的输入、事件身份与整笔事务回归（完全离线）。"""
import copy
import json
import re
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from tools import migrate_json_to_postgres as migration

WHEN = "2026-10-09T08:00:00"


def report(**changes):
    item = {"student_id": "S001", "session_id": "E1", "timestamp": WHEN,
            "llm_available": False, "objective": {"results": [{"question_id": "Q1", "given": "B", "correct": 0, "score": 0}]},
            "kp_mastery": {"1": {"score": 0}}, "needs_review": [{"question_id": "Q1"}]}
    item.update(changes)
    return item


def practice(**changes):
    item = {"student_id": "S001", "question_id": "Q1", "kp_ids": [1], "correct": 0,
            "duration_sec": 12, "timestamp": WHEN, "student_answer": "B"}
    item.update(changes)
    return item


def snapshot(**changes):
    item = {"student_id": "S001", "timestamp": WHEN, "avg_mastery": 0.2, "per_kp": {"1": 0.2}}
    item.update(changes)
    return item


def write_source(directory, *, grades=None, progress=None, snapshots=None):
    documents = {
        "students.json": {"students": {"S001": {"student_id": "S001", "name": "学生甲", "class_name": "一班", "group": "G1"}}},
        "exam_sessions.json": {"sessions": {"E1": {"id": "E1", "name": "考试", "owner_id": "teacher-a",
                                                       "status": "review_pending", "created_at": WHEN}}},
        "grade_records.json": {"exams": {"S001": grades if grades is not None else [report()]}},
        "progress_data.json": {"records": progress if progress is not None else [practice(submission_id="submit-1")],
                               "snapshots": snapshots if snapshots is not None else [snapshot()]},
        "homework.json": {"homeworks": [{"id": "HW1", "title": "练习", "question_ids": ["Q1"], "target": "students:S001",
                                          "owner_id": "teacher-a", "created_at": WHEN, "submissions": {}}]},
        "review_queue.json": {"items": [{"id": "RV1", "student_id": "S001", "session_id": "E1", "question_id": "Q1",
                                           "status": "pending", "created_at": WHEN}]},
    }
    for name, value in documents.items():
        (directory / name).write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    return documents


class MemoryConnection:
    """最小事务适配器；模拟迁移用的主键冲突/RETURNING 和真实回滚边界。"""

    def __init__(self):
        self.tables = {name: {} for name in ("students", "exam_sessions", "grade_reports", "practice_records",
                                             "mastery_snapshots", "homeworks", "review_items", "json_migration_records")}
        self.fail_table = None
        self.transactions = 0

    @contextmanager
    def transaction(self):
        before = copy.deepcopy(self.tables)
        self.transactions += 1
        try:
            yield
        except Exception:
            self.tables = before
            raise

    @contextmanager
    def cursor(self):
        yield MemoryCursor(self)


class MemoryCursor:
    def __init__(self, connection):
        self.connection = connection
        self.rows = []

    def execute(self, sql, params=()):
        query = " ".join(sql.split())
        tables = self.connection.tables
        self.rows = []
        if query.startswith("--") or query.startswith("CREATE") or "pg_advisory_xact_lock" in query:
            return
        if query.startswith("UPDATE json_migration_records"):
            tables["json_migration_records"][params[1]]["target_id"] = params[0]
            return
        if query.startswith("SELECT id,report FROM grade_reports"):
            self.rows = [(row["id"], copy.deepcopy(row["report"])) for row in tables["grade_reports"].values()
                         if row["student_id"] == params[0] and row["session_id"] == params[1] and row["created_at"] == params[2]]
            self.rows.sort(key=lambda row: row[0])
            return
        if query.startswith("SELECT id,question_id,student_answer FROM practice_records"):
            self.rows = [(row["id"], row["question_id"], row["student_answer"]) for row in tables["practice_records"].values()
                         if row["student_id"] == params[0] and row["submission_id"] == params[1]]
            return
        match = re.match(r"INSERT INTO (\w+)\(([^)]+)\)", query)
        assert match, f"Unhandled migration SQL: {query}"
        table, columns = match.groups()
        if self.connection.fail_table == table:
            raise RuntimeError("injected SQL failure")
        row = dict(zip(columns.split(","), params))
        for key in ("report", "kp_ids", "per_kp", "payload", "question_ids"):
            if key in row:
                row[key] = json.loads(row[key])
        if table == "json_migration_records":
            key = row["source_key"]
        elif table == "students":
            key = row["student_id"]
        elif table in {"exam_sessions", "homeworks", "review_items"}:
            key = row["id"]
        else:
            key = max(tables[table], default=0) + 1
            row["id"] = key
            if table == "practice_records" and row["submission_id"] is not None:
                if any(existing["student_id"] == row["student_id"] and existing["submission_id"] == row["submission_id"]
                       for existing in tables[table].values()):
                    return
        if key in tables[table]:
            return
        tables[table][key] = copy.deepcopy(row)
        self.rows = [(key,)]

    def fetchone(self):
        return self.rows.pop(0) if self.rows else None

    def fetchall(self):
        rows, self.rows = self.rows, []
        return rows


def events(data, table):
    return [event for event in migration.iter_events(data) if event.table == table]


def test_apply_preserves_owner_and_practice_answer_and_submission(tmp_path):
    write_source(tmp_path)
    data = migration.collect(tmp_path)
    conn = MemoryConnection()
    result = migration.migrate(conn, data, initialize_schema=False)
    assert conn.tables["exam_sessions"]["E1"]["owner_id"] == "teacher-a"
    record = conn.tables["practice_records"][1]
    assert record["student_answer"] == "B" and record["submission_id"] == "submit-1"
    assert conn.tables["homeworks"]["HW1"]["payload"]["owner_id"] == "teacher-a"
    assert all(counts["inserted"] == 1 for counts in result.values())
    assert all(row["target_id"] for row in conn.tables["json_migration_records"].values())


def test_repeated_apply_keeps_every_event_count(tmp_path):
    write_source(tmp_path)
    data = migration.collect(tmp_path)
    conn = MemoryConnection()
    migration.migrate(conn, data, initialize_schema=False)
    before = copy.deepcopy(conn.tables)
    result = migration.migrate(conn, data, initialize_schema=False)
    assert conn.tables == before
    assert all(counts["skipped"] == 1 and counts["inserted"] == 0 for counts in result.values())


def test_same_second_identical_and_distinct_real_events_are_preserved(tmp_path):
    write_source(tmp_path, grades=[report(session_id=None), report(session_id=None), report(session_id=None, summary={"score": 1})],
                 progress=[practice(), practice(), practice(student_answer="C")],
                 snapshots=[snapshot(), snapshot(), snapshot(avg_mastery=0.8, per_kp={"1": 0.8})])
    data = migration.collect(tmp_path)
    conn = MemoryConnection()
    migration.migrate(conn, data, initialize_schema=False)
    for table in ("grade_reports", "practice_records", "mastery_snapshots"):
        assert len(conn.tables[table]) == 3
        assert len({event.source_key for event in events(data, table)}) == 3
    migration.migrate(conn, data, initialize_schema=False)
    assert all(len(conn.tables[table]) == 3 for table in ("grade_reports", "practice_records", "mastery_snapshots"))


def test_new_same_second_repeated_event_appends_once(tmp_path):
    write_source(tmp_path, progress=[practice()], snapshots=[snapshot()])
    conn = MemoryConnection()
    migration.migrate(conn, migration.collect(tmp_path), initialize_schema=False)
    write_source(tmp_path, progress=[practice(), practice()], snapshots=[snapshot(), snapshot()])
    result = migration.migrate(conn, migration.collect(tmp_path), initialize_schema=False)
    assert result["practice_records"]["inserted"] == result["mastery_snapshots"]["inserted"] == 1
    migration.migrate(conn, migration.collect(tmp_path), initialize_schema=False)
    assert len(conn.tables["practice_records"]) == len(conn.tables["mastery_snapshots"]) == 2


def test_grade_identity_ignores_review_score_mastery_and_online_changes(tmp_path):
    write_source(tmp_path)
    data = migration.collect(tmp_path)
    before = events(data, "grade_reports")[0]
    item = data.grades["S001"][0]
    item["objective"]["results"][0].update(correct=1, score=1, needs_review=False)
    item.update(kp_mastery={"1": {"score": 1}}, needs_review=[], reassessments=[{"score": 0.9}], practice_updated_at=WHEN)
    after = events(data, "grade_reports")[0]
    assert after.source_key == before.source_key
    assert after.fingerprint != before.fingerprint


def test_changed_source_does_not_replace_reviewed_grade_or_business_states(tmp_path):
    write_source(tmp_path)
    data = migration.collect(tmp_path)
    conn = MemoryConnection()
    migration.migrate(conn, data, initialize_schema=False)
    conn.tables["grade_reports"][1]["report"]["needs_review"] = []
    conn.tables["grade_reports"][1]["report"]["objective"]["results"][0]["score"] = 1
    conn.tables["exam_sessions"]["E1"]["status"] = "rechecked"
    conn.tables["review_items"]["RV1"]["status"] = "resolved"
    conn.tables["homeworks"]["HW1"]["payload"]["submissions"] = {"S001": {"score": 1}}
    conn.tables["students"]["S001"]["class_name"] = "新班级"
    data.grades["S001"][0]["kp_mastery"] = {"1": {"score": 0.1}}
    data.students["S001"]["name"] = "旧副本姓名"
    before = copy.deepcopy(conn.tables)
    migration.migrate(conn, data, initialize_schema=False)
    assert conn.tables == before


def test_existing_reviewed_report_without_ledger_is_reused(tmp_path):
    write_source(tmp_path)
    data = migration.collect(tmp_path)
    conn = MemoryConnection()
    reviewed = report()
    reviewed["objective"]["results"][0].update(correct=1, score=1)
    reviewed["needs_review"] = []
    conn.tables["grade_reports"][23] = {"id": 23, "student_id": "S001", "session_id": "E1", "created_at": WHEN, "report": reviewed}
    result = migration.migrate(conn, data, initialize_schema=False)
    assert result["grade_reports"]["already_present"] == 1
    assert list(conn.tables["grade_reports"]) == [23]
    assert conn.tables["grade_reports"][23]["report"]["needs_review"] == []


def test_existing_entities_without_ledger_keep_their_states(tmp_path):
    write_source(tmp_path)
    data = migration.collect(tmp_path)
    conn = MemoryConnection()
    conn.tables["students"]["S001"] = {"student_id": "S001", "name": "已有姓名"}
    conn.tables["exam_sessions"]["E1"] = {"id": "E1", "status": "rechecked", "owner_id": "teacher-b"}
    conn.tables["homeworks"]["HW1"] = {"id": "HW1", "payload": {"submissions": {"S001": {"score": 1}}}}
    conn.tables["review_items"]["RV1"] = {"id": "RV1", "status": "resolved"}
    existing = {table: copy.deepcopy(conn.tables[table]) for table in ("students", "exam_sessions", "homeworks", "review_items")}
    result = migration.migrate(conn, data, initialize_schema=False)
    assert all(conn.tables[table] == rows and result[table]["already_present"] == 1 for table, rows in existing.items())


def test_submission_id_source_retries_are_single_event(tmp_path):
    write_source(tmp_path, progress=[practice(submission_id="submit-1"), practice(submission_id="submit-1")])
    conn = MemoryConnection()
    result = migration.migrate(conn, migration.collect(tmp_path), initialize_schema=False)
    assert len(conn.tables["practice_records"]) == 1
    assert result["practice_records"] == {"inserted": 1, "already_present": 0, "skipped": 1}


def test_existing_online_submission_is_preserved(tmp_path):
    write_source(tmp_path)
    conn = MemoryConnection()
    conn.tables["practice_records"][9] = {"id": 9, "student_id": "S001", "question_id": "Q1", "student_answer": "B",
                                           "submission_id": "submit-1", "correct": True, "duration_sec": 88}
    result = migration.migrate(conn, migration.collect(tmp_path), initialize_schema=False)
    assert result["practice_records"]["already_present"] == 1
    assert list(conn.tables["practice_records"]) == [9]
    assert conn.tables["practice_records"][9]["duration_sec"] == 88


def test_conflicting_online_submission_rolls_back_all_other_writes(tmp_path):
    write_source(tmp_path)
    conn = MemoryConnection()
    conn.tables["practice_records"][9] = {"id": 9, "student_id": "S001", "question_id": "Q2", "student_answer": "C", "submission_id": "submit-1"}
    before = copy.deepcopy(conn.tables)
    with pytest.raises(migration.MigrationInputError, match="submission_id"):
        migration.migrate(conn, migration.collect(tmp_path), initialize_schema=False)
    assert conn.tables == before


def test_late_sql_failure_rolls_back_ledger_and_business_rows(tmp_path):
    write_source(tmp_path)
    conn = MemoryConnection()
    conn.fail_table = "review_items"
    with pytest.raises(RuntimeError, match="injected"):
        migration.migrate(conn, migration.collect(tmp_path), initialize_schema=False)
    assert conn.transactions == 1
    assert all(not rows for rows in conn.tables.values())
    conn.fail_table = None
    migration.migrate(conn, migration.collect(tmp_path), initialize_schema=False)
    assert len(conn.tables["review_items"]) == len(conn.tables["grade_reports"]) == 1


@pytest.mark.parametrize("raw", ["{", "[]", '{"students":[]}', '{"students":{},"students":{}}', '{"students": {"S001": {"score":NaN}}}'])
def test_invalid_json_or_structure_fails_instead_of_becoming_empty(tmp_path, raw):
    (tmp_path / "students.json").write_text(raw, encoding="utf-8")
    with pytest.raises(migration.MigrationInputError, match="students.json"):
        migration.collect(tmp_path)


@pytest.mark.parametrize("changes", [{"correct": "false"}, {"duration_sec": -1}, {"timestamp": "bad-time"},
                                      {"kp_ids": [-1]}, {"kp_ids": [True]}, {"question_id": None},
                                      {"student_answer": {}}, {"submission_id": ""}])
def test_invalid_practice_fields_fail_before_database(tmp_path, changes):
    write_source(tmp_path, progress=[practice(**changes)])
    with pytest.raises(migration.MigrationInputError, match="progress_data.json"):
        migration.collect(tmp_path)


def test_conflicting_source_submission_is_rejected(tmp_path):
    write_source(tmp_path, progress=[practice(submission_id="one"), practice(submission_id="one", student_answer="C")])
    with pytest.raises(migration.MigrationInputError, match="submission_id"):
        migration.collect(tmp_path)


def test_missing_referenced_session_is_reported(tmp_path):
    write_source(tmp_path, grades=[report(session_id="missing")])
    with pytest.raises(migration.MigrationInputError, match="考试会话"):
        migration.collect(tmp_path)


def test_missing_optional_files_are_explicitly_reported(tmp_path, capsys):
    assert migration.main(["--data-dir", str(tmp_path)]) == 0
    output = capsys.readouterr().out
    assert "students.json" in output and "缺失源文件" in output and "未连接数据库" in output
    data = migration.collect(tmp_path)
    assert len(data.missing_files) == 6
    assert all(count == 0 for count in data.counts().values())


def test_default_dry_run_ignores_production_database_url(tmp_path, monkeypatch, capsys):
    write_source(tmp_path)
    monkeypatch.setenv("DATABASE_URL", "postgresql://private_user:private_password@production/private")
    def forbidden_connect(_url):
        pytest.fail("dry-run must never connect")
    monkeypatch.setitem(__import__("sys").modules, "psycopg", SimpleNamespace(connect=forbidden_connect))
    assert migration.main(["--data-dir", str(tmp_path)]) == 0
    assert "private" not in capsys.readouterr().out


def test_apply_requires_explicit_url_even_when_environment_is_set(tmp_path, monkeypatch, capsys):
    write_source(tmp_path)
    monkeypatch.setenv("DATABASE_URL", "postgresql://private_password@production/private")
    with pytest.raises(SystemExit) as exc:
        migration.main(["--apply", "--data-dir", str(tmp_path)])
    assert exc.value.code == 2
    output = capsys.readouterr()
    assert "必须显式" in output.err and "private" not in output.out + output.err


def test_cli_bad_input_never_connects_and_hides_record_details(tmp_path, monkeypatch, capsys):
    (tmp_path / "students.json").write_text('{"students": "private_student_info"}', encoding="utf-8")
    monkeypatch.setitem(__import__("sys").modules, "psycopg", SimpleNamespace(connect=lambda _url: pytest.fail("bad input must not connect")))
    with pytest.raises(SystemExit) as exc:
        migration.main(["--apply", "--data-dir", str(tmp_path), "--database-url", "postgresql://private_password@production/private"])
    assert exc.value.code == 2
    output = capsys.readouterr()
    assert "输入校验失败" in output.err and "private" not in output.out + output.err


def test_cli_database_error_is_sanitized(tmp_path, monkeypatch, capsys):
    write_source(tmp_path)
    def fail(_url):
        raise RuntimeError("private_password and private_answer in database error")
    monkeypatch.setitem(__import__("sys").modules, "psycopg", SimpleNamespace(connect=fail))
    with pytest.raises(SystemExit) as exc:
        migration.main(["--apply", "--data-dir", str(tmp_path), "--database-url", "postgresql://private_password@temporary/private"])
    assert exc.value.code == 1
    output = capsys.readouterr()
    assert "事务已回滚" in output.err and "private" not in output.out + output.err


def test_missing_profiles_from_grade_and_progress_are_filled(tmp_path):
    write_source(tmp_path, grades=[report(student_id="S001")], progress=[practice(student_id=9)])
    (tmp_path / "students.json").write_text('{"students":{}}', encoding="utf-8")
    data = migration.collect(tmp_path)
    assert set(data.students) == {"S001", "9"}


def test_reordered_different_practice_events_keep_stable_keys(tmp_path):
    write_source(tmp_path, progress=[practice(), practice(student_answer="C")])
    data = migration.collect(tmp_path)
    first = {event.source_key for event in events(data, "practice_records")}
    data.progress.reverse()
    assert {event.source_key for event in events(data, "practice_records")} == first
