"""将已停止写入的 JSON 业务快照迁移到 PostgreSQL。

默认 dry-run；缺失文件会列出，损坏文件/无效记录会中止，不会当作空库。
--apply 必须显式指定数据库。整个迁移在一个事务内，只插入缺失数据：
已有档案、会话、报告、作业和复核状态不会被旧 JSON 覆盖。
事件按原始身份及 occurrence 记账，同秒重复作答/快照仍作为独立事件。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class MigrationInputError(ValueError):
    """源快照不可安全迁移；错误只包含文件/字段，不输出学生或答案。"""


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("JSON 包含重复对象键")
        result[key] = value
    return result


def _invalid_constant(_value):
    raise ValueError("JSON 包含非有限数值")


def load(name, fallback, data_dir=None):
    path = Path(data_dir or ROOT / "data") / name
    try:
        with path.open(encoding="utf-8-sig") as file:
            value = json.load(file, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    except FileNotFoundError:
        return fallback
    except (OSError, UnicodeError, ValueError) as exc:
        raise MigrationInputError(f"{name}: 无法读取有效 JSON（{type(exc).__name__}）") from None
    if not isinstance(value, dict):
        raise MigrationInputError(f"{name}: 根节点必须是对象")
    return value


def _container(document, key, expected, name):
    if key not in document or not isinstance(document[key], expected):
        raise MigrationInputError(f"{name}: {key} 必须是 {expected.__name__}")
    return document[key]


def _mapping(value, context):
    if not isinstance(value, dict):
        raise MigrationInputError(f"{context}: 记录必须是对象")
    return value


def _text(value, context, *, optional=False):
    if value is None and optional:
        return None
    if not isinstance(value, (str, int)) or isinstance(value, bool) or not str(value).strip():
        raise MigrationInputError(f"{context}: 必须是非空标识")
    return str(value)


def _time(value, context, *, optional=False):
    if value is None and optional:
        return
    if not isinstance(value, str):
        raise MigrationInputError(f"{context}: 必须是 ISO 时间字符串")
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise MigrationInputError(f"{context}: 时间格式无效") from None


def _number(value, context, *, minimum=None, maximum=None):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise MigrationInputError(f"{context}: 必须是有限数值")
    if (minimum is not None and value < minimum) or (maximum is not None and value > maximum):
        raise MigrationInputError(f"{context}: 数值超出范围")


def _plain_text(value, context, *, optional=False):
    if value is None and optional:
        return
    if not isinstance(value, str):
        raise MigrationInputError(f"{context}: 必须是字符串")


@dataclass
class MigrationData:
    students: dict
    grades: dict
    sessions: dict
    progress: list
    snapshots: list
    homeworks: list
    reviews: list
    missing_files: list = field(default_factory=list)

    def counts(self):
        return {"students": len(self.students), "exam_sessions": len(self.sessions),
                "grade_reports": sum(len(items) for items in self.grades.values()),
                "practice_records": len(self.progress), "mastery_snapshots": len(self.snapshots),
                "homeworks": len(self.homeworks), "review_items": len(self.reviews)}


def collect(data_dir=None):
    """只读并校验指定目录；不创建仓储单例、不连接数据库。"""
    directory = Path(data_dir or ROOT / "data")
    if not directory.is_dir():
        raise MigrationInputError("--data-dir 必须是存在的目录")
    defaults = {"students.json": {"students": {}}, "grade_records.json": {"exams": {}},
                "exam_sessions.json": {"sessions": {}}, "progress_data.json": {"records": [], "snapshots": []},
                "homework.json": {"homeworks": []}, "review_queue.json": {"items": []}}
    documents = {name: load(name, fallback, directory) for name, fallback in defaults.items()}
    students = _container(documents["students.json"], "students", dict, "students.json")
    grades = _container(documents["grade_records.json"], "exams", dict, "grade_records.json")
    sessions = _container(documents["exam_sessions.json"], "sessions", dict, "exam_sessions.json")
    progress = _container(documents["progress_data.json"], "records", list, "progress_data.json")
    snapshots = _container(documents["progress_data.json"], "snapshots", list, "progress_data.json")
    homeworks = _container(documents["homework.json"], "homeworks", list, "homework.json")
    reviews = _container(documents["review_queue.json"], "items", list, "review_queue.json")
    data = MigrationData(students, grades, sessions, progress, snapshots, homeworks, reviews,
                         [name for name in defaults if not (directory / name).exists()])
    validate(data)
    ids = set(students) | set(grades) | {str(item["student_id"]) for item in progress + snapshots + reviews}
    for sid in ids:
        students.setdefault(sid, {"student_id": sid, "name": "", "class_name": "", "group": ""})
    return data


def validate(data):
    for sid, item in data.students.items():
        context = "students.json.students"
        _text(sid, context)
        _mapping(item, context)
        if item.get("student_id") is not None and str(item["student_id"]) != sid:
            raise MigrationInputError(f"{context}: student_id 与对象键不一致")
        for key in ("name", "class_name", "group"):
            _plain_text(item.get(key, ""), f"{context}.{key}")
        for key in ("created_at", "updated_at"):
            _time(item.get(key), f"{context}.{key}", optional=True)
    for sid, item in data.sessions.items():
        context = "exam_sessions.json.sessions"
        _mapping(item, context)
        if _text(item.get("id"), f"{context}.id") != sid:
            raise MigrationInputError(f"{context}: id 与对象键不一致")
        _plain_text(item.get("name"), f"{context}.name")
        _plain_text(item.get("source", "answer_sheet"), f"{context}.source")
        _text(item.get("owner_id"), f"{context}.owner_id", optional=True)
        if item.get("status") not in {"grading", "review_pending", "diagnosed", "rechecked"}:
            raise MigrationInputError(f"{context}: status 无效")
        _time(item.get("created_at"), f"{context}.created_at")
        _time(item.get("updated_at"), f"{context}.updated_at", optional=True)
    for sid, entries in data.grades.items():
        context = "grade_records.json.exams"
        _text(sid, context)
        if not isinstance(entries, list):
            raise MigrationInputError(f"{context}: 每个学生的报告必须是数组")
        for item in entries:
            _mapping(item, context)
            if item.get("student_id") is not None and str(item["student_id"]) != sid:
                raise MigrationInputError(f"{context}: student_id 与对象键不一致")
            _time(item.get("timestamp"), f"{context}.timestamp")
            _validate_session(item, data, context)
            if not isinstance(item.get("llm_available", False), bool):
                raise MigrationInputError(f"{context}.llm_available: 必须是布尔值")
            for key in ("objective", "question_snapshots", "submitted_answers"):
                if key in item:
                    _mapping(item[key], f"{context}.{key}")
            for key in ("programming", "short_answer", "answer_records"):
                if key in item and (not isinstance(item[key], list) or any(not isinstance(row, dict) for row in item[key])):
                    raise MigrationInputError(f"{context}.{key}: 必须是对象数组")
            results = item.get("objective", {}).get("results", [])
            if not isinstance(results, list) or any(not isinstance(row, dict) for row in results):
                raise MigrationInputError(f"{context}.objective.results: 必须是对象数组")
    seen_submissions = {}
    for item in data.progress:
        context = "progress_data.json.records"
        _mapping(item, context)
        sid = _text(item.get("student_id"), f"{context}.student_id")
        qid = _text(item.get("question_id"), f"{context}.question_id")
        _time(item.get("timestamp"), f"{context}.timestamp")
        if type(item.get("correct")) not in (bool, int) or item["correct"] not in (0, 1):
            raise MigrationInputError(f"{context}.correct: 必须是 0/1 或布尔值")
        _number(item.get("duration_sec", 0), f"{context}.duration_sec", minimum=0)
        kps = item.get("kp_ids", [])
        if not isinstance(kps, list) or any(type(kp) is not int or kp < 1 for kp in kps):
            raise MigrationInputError(f"{context}.kp_ids: 必须是正整数数组")
        _plain_text(item.get("student_answer"), f"{context}.student_answer", optional=True)
        submission = item.get("submission_id")
        if submission is not None:
            _plain_text(submission, f"{context}.submission_id")
            if not submission.strip() or len(submission) > 160:
                raise MigrationInputError(f"{context}.submission_id: 长度无效")
            identity = (qid, item.get("student_answer"))
            previous = seen_submissions.setdefault((sid, submission), identity)
            if previous != identity:
                raise MigrationInputError(f"{context}: 同一 submission_id 对应不同题目或作答")
    for item in data.snapshots:
        context = "progress_data.json.snapshots"
        _mapping(item, context)
        _text(item.get("student_id"), f"{context}.student_id")
        _time(item.get("timestamp"), f"{context}.timestamp")
        _number(item.get("avg_mastery", 0), f"{context}.avg_mastery", minimum=0, maximum=1)
        for value in _mapping(item.get("per_kp", {}), f"{context}.per_kp").values():
            _number(value, f"{context}.per_kp", minimum=0, maximum=1)
    for kind, entries in (("homework.json.homeworks", data.homeworks), ("review_queue.json.items", data.reviews)):
        ids = set()
        for item in entries:
            _mapping(item, kind)
            identifier = _text(item.get("id"), f"{kind}.id")
            if identifier in ids:
                raise MigrationInputError(f"{kind}: 重复业务 id")
            ids.add(identifier)
            _time(item.get("created_at"), f"{kind}.created_at")
            if kind.startswith("homework"):
                _plain_text(item.get("title", ""), f"{kind}.title")
                if not isinstance(item.get("question_ids", []), list):
                    raise MigrationInputError(f"{kind}.question_ids: 必须是数组")
                _plain_text(item.get("target", "all"), f"{kind}.target")
                _plain_text(item.get("deadline") or "", f"{kind}.deadline")
            else:
                _text(item.get("student_id"), f"{kind}.student_id")
                _text(item.get("question_id"), f"{kind}.question_id")
                _validate_session(item, data, kind)
                if item.get("status", "pending") not in {"pending", "resolved"}:
                    raise MigrationInputError(f"{kind}.status: 无效状态")
                _time(item.get("decided_at"), f"{kind}.decided_at", optional=True)


def _validate_session(item, data, context):
    sid = _text(item.get("session_id"), f"{context}.session_id", optional=True)
    if sid is not None and sid not in data.sessions:
        raise MigrationInputError(f"{context}: 引用的考试会话未包含在源快照")


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _fingerprint(value):
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _grade_identity(sid, item):
    # 只取题号和原始作答。人工评分、掌握度、复测等变化不改变报告身份。
    objective = item.get("objective", {}).get("results", [])
    questions = {str(row["question_id"]) for row in objective + item.get("programming", []) + item.get("short_answer", [])
                 if row.get("question_id") is not None}
    questions.update(str(row["question_raw_id"]) for row in item.get("answer_records", []) if row.get("question_raw_id") is not None)
    questions.update(str(qid) for qid in item.get("question_snapshots", {}))
    answers = sorted([[str(row.get("question_id")), row.get("given")] for row in objective], key=_json)
    return {"student_id": str(sid), "session_id": item.get("session_id"), "timestamp": item["timestamp"],
            "questions": sorted(questions), "objective_answers": answers,
            "submitted_answers": item.get("submitted_answers", {})}


@dataclass(frozen=True)
class MigrationEvent:
    table: str
    kind: str
    source_key: str
    fingerprint: str
    identity: dict
    occurrence: int
    item: dict
    student_id: str | None = None


def iter_events(data):
    """稳定来源键不依赖可变评分；occurrence 保留真实重复事件。"""
    occurrences = Counter()

    def event(table, kind, identity, item, sid=None, *, unique=False):
        digest = _fingerprint(identity)
        index = 0 if unique else occurrences[(kind, digest)]
        occurrences[(kind, digest)] += 1
        return MigrationEvent(table, kind, f"{kind}:{digest}:{index}", _fingerprint(item), identity, index, item, sid)

    for sid, item in data.students.items():
        yield event("students", "students.json/students", {"student_id": sid}, item, sid, unique=True)
    for item in data.sessions.values():
        yield event("exam_sessions", "exam_sessions.json/sessions", {"id": str(item["id"])}, item, unique=True)
    for sid, entries in data.grades.items():
        for item in entries:
            yield event("grade_reports", "grade_records.json/exams", _grade_identity(sid, item), item, sid)
    for item in data.progress:
        sid = str(item["student_id"])
        submission = item.get("submission_id")
        identity = {"student_id": sid, "submission_id": submission} if submission is not None else {
            "student_id": sid, "question_id": str(item["question_id"]), "timestamp": item["timestamp"],
            "student_answer": item.get("student_answer")}
        yield event("practice_records", "progress_data.json/records", identity, item, sid, unique=submission is not None)
    for item in data.snapshots:
        sid = str(item["student_id"])
        yield event("mastery_snapshots", "progress_data.json/snapshots", {"student_id": sid, "timestamp": item["timestamp"]}, item, sid)
    for item in data.homeworks:
        yield event("homeworks", "homework.json/homeworks", {"id": str(item["id"])}, item, unique=True)
    for item in data.reviews:
        yield event("review_items", "review_queue.json/items", {"id": str(item["id"])}, item, str(item["student_id"]), unique=True)


def _insert(cur, event):
    """返回 (目标主键, 是否新插入)。冲突时保留数据库已有业务状态。"""
    item, sid, table = event.item, event.student_id, event.table
    if table == "students":
        cur.execute("""INSERT INTO students(student_id,name,class_name,student_group,created_at,updated_at)
            VALUES (%s,%s,%s,%s,COALESCE(%s::timestamptz,now()),COALESCE(%s::timestamptz,now()))
            ON CONFLICT(student_id) DO NOTHING RETURNING student_id""",
                    (sid, item.get("name", ""), item.get("class_name", ""), item.get("group", ""), item.get("created_at"), item.get("updated_at")))
        row = cur.fetchone()
        return sid, bool(row)
    if table == "exam_sessions":
        cur.execute("""INSERT INTO exam_sessions(id,name,source,owner_id,status,created_at,updated_at)
            VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(id) DO NOTHING RETURNING id""",
                    (str(item["id"]), item["name"], item.get("source", "answer_sheet"),
                     str(item["owner_id"]) if item.get("owner_id") is not None else None,
                     item["status"], item["created_at"], item.get("updated_at")))
        row = cur.fetchone()
        return str(item["id"]), bool(row)
    if table == "grade_reports":
        # 可接续旧版未记账的迁移。按原始身份及 occurrence 复用报告，
        # 不把旧 JSON 的待复核副本重新插为最新报告。
        cur.execute("""SELECT id,report FROM grade_reports WHERE student_id=%s
            AND session_id IS NOT DISTINCT FROM %s AND created_at=%s ORDER BY id""",
                    (sid, item.get("session_id"), item["timestamp"]))
        matching = []
        for target_id, report in cur.fetchall():
            report = json.loads(report) if isinstance(report, str) else report
            if _grade_identity(sid, report) == event.identity:
                matching.append(target_id)
        if len(matching) > event.occurrence:
            return str(matching[event.occurrence]), False
        cur.execute("""INSERT INTO grade_reports(student_id,session_id,created_at,llm_available,report)
            VALUES (%s,%s,%s,%s,%s) RETURNING id""",
                    (sid, item.get("session_id"), item["timestamp"], item.get("llm_available", False), _json(item)))
    elif table == "practice_records":
        cur.execute("""INSERT INTO practice_records(student_id,question_id,kp_ids,correct,duration_sec,answered_at,student_answer,submission_id)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (student_id,submission_id)
            WHERE submission_id IS NOT NULL DO NOTHING RETURNING id""",
                    (sid, str(item["question_id"]), _json(item.get("kp_ids", [])), bool(item["correct"]),
                     item.get("duration_sec", 0), item["timestamp"], item.get("student_answer"), item.get("submission_id")))
        row = cur.fetchone()
        if row:
            return str(row[0]), True
        cur.execute("SELECT id,question_id,student_answer FROM practice_records WHERE student_id=%s AND submission_id=%s",
                    (sid, item["submission_id"]))
        row = cur.fetchone()
        if not row or str(row[1]) != str(item["question_id"]) or row[2] != item.get("student_answer"):
            raise MigrationInputError("progress_data.json.records: submission_id 与数据库已有题目或作答冲突")
        return str(row[0]), False
    elif table == "mastery_snapshots":
        cur.execute("""INSERT INTO mastery_snapshots(student_id,captured_at,average_mastery,per_kp)
            VALUES (%s,%s,%s,%s) RETURNING id""",
                    (sid, item["timestamp"], item.get("avg_mastery", 0), _json(item.get("per_kp", {}))))
    elif table == "homeworks":
        cur.execute("""INSERT INTO homeworks(id,title,question_ids,deadline,target,created_at,payload)
            VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(id) DO NOTHING RETURNING id""",
                    (str(item["id"]), item.get("title", ""), _json(item.get("question_ids", [])), item.get("deadline") or "",
                     item.get("target", "all"), item["created_at"], _json(item)))
        row = cur.fetchone()
        return str(item["id"]), bool(row)
    elif table == "review_items":
        cur.execute("""INSERT INTO review_items(id,student_id,session_id,question_id,status,payload,created_at,decided_at)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(id) DO NOTHING RETURNING id""",
                    (str(item["id"]), sid, item.get("session_id"), str(item["question_id"]), item.get("status", "pending"),
                     _json(item), item["created_at"], item.get("decided_at")))
        row = cur.fetchone()
        return str(item["id"]), bool(row)
    else:
        raise ValueError("未知迁移表")
    return str(cur.fetchone()[0]), True


def migrate(conn, data, *, initialize_schema=True):
    """在调用者提供的连接上执行整笔事务；失败回滚账本和所有业务行。

    conn 可以是 psycopg.Connection。无需读取环境变量，也不会关闭调用者的连接。
    对正在使用的库，已有行优先；先停 JSON 写入并备份，再迁移和切换仓储。
    """
    validate(data)
    counts = {table: {"inserted": 0, "already_present": 0, "skipped": 0} for table in data.counts()}
    with conn.transaction(), conn.cursor() as cur:
        if initialize_schema:
            cur.execute((ROOT / "database" / "schema.sql").read_text(encoding="utf-8"))
        # 同一数据库的迁移串行执行；在线业务无需参与此锁。
        cur.execute("SELECT pg_advisory_xact_lock(%s)", (721684934,))
        for event in iter_events(data):
            cur.execute("""INSERT INTO json_migration_records(source_key,source_kind,source_fingerprint,target_table,target_id)
                VALUES (%s,%s,%s,%s,%s) ON CONFLICT(source_key) DO NOTHING RETURNING source_key""",
                        (event.source_key, event.kind, event.fingerprint, event.table, ""))
            if not cur.fetchone():
                counts[event.table]["skipped"] += 1
                continue
            target_id, inserted = _insert(cur, event)
            cur.execute("UPDATE json_migration_records SET target_id=%s WHERE source_key=%s", (target_id, event.source_key))
            counts[event.table]["inserted" if inserted else "already_present"] += 1
    return counts


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="显式写入指定 PostgreSQL 数据库")
    mode.add_argument("--dry-run", action="store_true", help="只校验输入，默认模式")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data", help="JSON 业务快照所在目录")
    parser.add_argument("--database-url", default="", help="--apply 必填；不会读取 DATABASE_URL 环境变量")
    args = parser.parse_args(argv)
    try:
        data = collect(args.data_dir)
    except MigrationInputError as exc:
        parser.exit(2, f"输入校验失败：{exc}\n")
    print("迁移清单：" + json.dumps(data.counts(), ensure_ascii=False))
    if data.missing_files:
        print("缺失源文件（计为未提供）：" + ", ".join(data.missing_files))
    print("策略：仅插入缺失数据，已存在业务状态保留；同身份重复事件按 occurrence 记账。")
    if not args.apply:
        print("Dry run 完成；未连接数据库。使用 --apply --data-dir <DIR> --database-url <URL> 执行迁移。")
        return 0
    from urllib.parse import urlsplit
    try:
        postgres_url = urlsplit(args.database_url).scheme in {"postgres", "postgresql"}
    except ValueError:
        postgres_url = False
    if not postgres_url:
        parser.exit(2, "--apply 必须显式提供 PostgreSQL --database-url。\n")
    try:
        import psycopg
    except ImportError:
        parser.exit(2, "请先安装 requirements-postgres.txt。\n")
    try:
        with psycopg.connect(args.database_url) as conn:
            result = migrate(conn, data)
    except Exception as exc:
        # 数据库异常可能包含 URL、SQL 参数、答案或学生标识；不回显原始异常。
        parser.exit(1, f"迁移失败，事务已回滚（{type(exc).__name__}）；请在隔离环境检查源快照和数据库结构。\n")
    print("迁移结果：" + json.dumps(result, ensure_ascii=False))
    print("迁移完成。保留旧 JSON 备份，确认验收后再切换运行时仓储。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
