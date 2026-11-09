"""练习幂等和 PostgreSQL 仓储等价性；使用 SQL 替身，不连接数据库。"""
import copy
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from utils.progress_tracker import ProgressTracker
from utils.postgres_progress_tracker import PostgresProgressTracker
from utils.postgres_grade_store import PostgresGradeStore
from utils.enhanced import build_profile, mastery_delta


class PracticeCursor:
    def __init__(self, connection):
        self.connection = connection
        self.row = None
        self.rows = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def execute(self, query, args=None):
        conn = self.connection
        conn.queries.append(query)
        if query.startswith(("ALTER ", "CREATE ", "INSERT INTO students")):
            return
        if query.startswith("INSERT INTO practice_records"):
            sid, qid, kps, correct, duration, when, answer, submission = args
            old = next((row for row in conn.records if row[0] == sid and row[7] == submission), None) if submission is not None else None
            if old:
                self.row = None
            else:
                conn.records.append((sid, qid, json.loads(kps), correct, duration, datetime.fromisoformat(when), answer, submission))
                self.row = (len(conn.records),)
        elif query.startswith("SELECT question_id,kp_ids,correct,duration_sec"):
            old = next((row for row in conn.records if row[0] == args[0] and row[7] == args[1]), None)
            self.row = (old[1], old[2], old[3], old[4], old[5], old[6]) if old else None
        elif query.startswith("INSERT INTO mastery_snapshots"):
            sid, when, average, per_kp = args
            conn.snapshots.append((sid, datetime.fromisoformat(when), average, json.loads(per_kp)))
        elif query.startswith("SELECT student_id,question_id"):
            self.rows = copy.deepcopy(conn.records)
        elif query.startswith("SELECT student_id,captured_at"):
            self.rows = copy.deepcopy(conn.snapshots)
        elif query.startswith("SELECT captured_at,average_mastery"):
            self.rows = [(row[1], row[2]) for row in conn.snapshots if row[0] == args[0]]
        elif query.startswith("SELECT answered_at::date"):
            days = {}
            for sid, qid, kps, correct, duration, when, answer, submission in conn.records:
                if sid == args[0]:
                    day = when.date().isoformat()
                    slot = days.setdefault(day, [0, 0, 0])
                    slot[0] += duration
                    slot[1] += int(correct)
                    slot[2] += 1
            self.rows = [(day, slot[0], slot[1] / slot[2], slot[2]) for day, slot in sorted(days.items())]
        else:
            raise AssertionError("Unexpected SQL: " + query)

    def fetchone(self):
        return self.row

    def fetchall(self):
        return self.rows


class PracticeConnection:
    def __init__(self):
        self.records = []
        self.snapshots = []
        self.queries = []
        self.rollbacks = 0

    def cursor(self):
        return PracticeCursor(self)

    def commit(self):
        pass

    def rollback(self):
        self.rollbacks += 1


@pytest.fixture
def postgres_tracker(monkeypatch):
    connection = PracticeConnection()
    monkeypatch.setitem(sys.modules, "psycopg", SimpleNamespace(connect=lambda url: connection))
    return PostgresProgressTracker("fake-database")


@pytest.mark.parametrize("kind", ["json", "postgres"])
def test_submission_retry_does_not_duplicate_evidence_or_duration(kind, tmp_path, postgres_tracker):
    tracker = ProgressTracker(str(tmp_path)) if kind == "json" else postgres_tracker
    first = tracker.add_practice(1, "Q001", [1], True, 60, "A", submission_id="attempt-1")
    retry = tracker.add_practice(1, "Q001", [1], True, 999, "A", submission_id="attempt-1")
    assert first["duplicate"] is False and retry["duplicate"] is True
    assert len(tracker.data["records"]) == 1
    assert tracker.get_progress(1)["daily_time"][0]["minutes"] == 1
    if kind == "json":
        assert ProgressTracker(str(tmp_path)).add_practice(1, "Q001", [1], True, 60, "A", submission_id="attempt-1")["duplicate"]


@pytest.mark.parametrize("kind", ["json", "postgres"])
@pytest.mark.parametrize("question,answer", [("Q002", "A"), ("Q001", "B")])
def test_submission_id_conflict_is_rejected_before_new_record(kind, question, answer, tmp_path, postgres_tracker):
    tracker = ProgressTracker(str(tmp_path)) if kind == "json" else postgres_tracker
    tracker.add_practice(1, "Q001", [1], True, 60, "A", submission_id="attempt-1")
    with pytest.raises(HTTPException) as failure:
        tracker.add_practice(1, question, [1], False, 60, answer, submission_id="attempt-1")
    assert failure.value.status_code == 422
    assert len(tracker.data["records"]) == 1


@pytest.mark.parametrize("kind", ["json", "postgres"])
def test_submission_id_is_scoped_to_student_and_old_calls_still_append(kind, tmp_path, postgres_tracker):
    tracker = ProgressTracker(str(tmp_path)) if kind == "json" else postgres_tracker
    tracker.add_practice(1, "Q001", [1], True, student_answer="A", submission_id="attempt-1")
    tracker.add_practice(2, "Q001", [1], False, student_answer="B", submission_id="attempt-1")
    tracker.add_practice(1, "Q001", [1], True)
    tracker.add_practice(1, "Q001", [1], True)
    assert len(tracker.data["records"]) == 4


@pytest.mark.parametrize("kind", ["json", "postgres"])
def test_concurrent_retries_create_one_record(kind, tmp_path, postgres_tracker):
    tracker = ProgressTracker(str(tmp_path)) if kind == "json" else postgres_tracker
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda n: tracker.add_practice(1, "Q001", [1], True, 60, "A", submission_id="same-attempt"), range(20)))
    assert sum(not result["duplicate"] for result in results) == 1
    assert len(tracker.data["records"]) == 1
    assert tracker.get_progress(1)["daily_time"][0]["minutes"] == 1


def test_postgres_upgrade_includes_partial_unique_index(postgres_tracker):
    queries = postgres_tracker.conn.queries
    assert any("ADD COLUMN IF NOT EXISTS submission_id" in query for query in queries)
    assert any("UNIQUE INDEX IF NOT EXISTS" in query and "WHERE submission_id IS NOT NULL" in query for query in queries)


def test_postgres_read_view_supports_profiles_and_real_mastery_snapshots(postgres_tracker):
    tracker = postgres_tracker
    tracker.add_practice(1, "Q001", [1], True, 60, "A", submission_id="attempt-1")
    tracker.add_practice(1, "Q002", [1, 2], False, 30, "B", submission_id="attempt-2")
    tracker.add_snapshot(1, {1: .2, 2: .4})
    tracker.add_snapshot(1, {1: .6, 2: .8})
    view = tracker.data
    assert view["records"][0]["student_id"] == 1 and view["records"][0]["kp_ids"] == [1]
    assert list(view["study_time"]["1"].values()) == [90]
    assert len(tracker.get_progress(1)["mastery_snapshots"]) == 2
    assert mastery_delta(tracker, 1)["delta"] == .4
    model = SimpleNamespace(get_student_mastery_uncertainty=lambda *args, **kwargs: ([.5, .7], [.1, .1]))
    graph = SimpleNamespace(get_kp_name=lambda kp: f"知识点 {kp}")
    profile = build_profile(tracker, model, graph, "cpu", 1, [1, 2])
    assert profile["overall"] == {"answer_count": 2, "accuracy": .5, "avg_duration_sec": 45.0}
    before = len(tracker.conn.records)
    view["records"].clear()
    assert len(tracker.data["records"]) == before


class GradeCursor:
    def __init__(self, connection):
        self.connection = connection

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def execute(self, query, args):
        if query.startswith("SELECT pg_advisory_xact_lock"):
            self.row = (None,)
        elif query.startswith("SELECT report"):
            # 放大未加整段锁时的读取-覆盖竞态，不接触数据库。
            self.row = (copy.deepcopy(self.connection.entry),)
            time.sleep(.001)
        elif query.startswith("UPDATE grade_reports"):
            self.connection.entry = json.loads(args[0])
        else:
            raise AssertionError("Unexpected SQL: " + query)

    def fetchone(self):
        return self.row


class GradeConnection:
    def __init__(self):
        self.entry = {"student_id": "1", "session_id": "exam", "kp_mastery": {"1": {"score": .2}}}

    def cursor(self):
        return GradeCursor(self)

    def commit(self):
        pass

    def rollback(self):
        pass


@pytest.fixture
def postgres_grade(monkeypatch):
    connection = GradeConnection()
    monkeypatch.setitem(sys.modules, "psycopg", SimpleNamespace(connect=lambda url: connection))
    return PostgresGradeStore("fake-database")


def test_postgres_grade_practice_updates_do_not_overwrite_concurrent_evidence(postgres_grade):
    store = postgres_grade
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda n: store.apply_practice_result("exam", "1", 1, True, "Q001", f"attempt-{n}"), range(24)))
    entry = store.get_exam("1", "exam")
    assert entry["kp_mastery"]["1"]["practice_count"] == 24
    assert len(entry["practice_submission_ids"]) == 24


def test_postgres_grade_reassessment_updates_preserve_all_snapshots(postgres_grade):
    store = postgres_grade
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda n: store.record_reassessment("1", "exam", {"id": str(n), "created_at": "2026-10-09T00:00:00"}), range(12)))
    entry = store.get_exam("1", "exam")
    assert len(entry["reassessments"]) == 12
    assert entry["kp_mastery"]["1"]["score"] == .2


def test_postgres_review_updates_original_grade_and_keeps_reassessment_history(postgres_grade, monkeypatch):
    store = postgres_grade
    store._conn.entry.update({"objective": {"results": [{"question_id": "Q001", "score": 0,
        "max_score": 4, "correct": 0, "needs_review": True}]}, "needs_review": [{"question_id": "Q001"}],
        "reassessments": [{"id": "snapshot-1", "created_at": "2026-10-09T00:00:00"}]})
    # 试题来自内存替身，避免测试读取真实题库或向其回写。
    monkeypatch.setattr("grading.grader.default_lookup", lambda qid: {"question_id": qid, "kp_id": 1})
    assert store.apply_review_decision("1", "Q001", "partial", .75, "exam")
    entry = store.get_exam("1", "exam")
    assert entry["objective"]["results"][0]["score"] == 3
    assert entry["objective"]["results"][0]["needs_review"] is False
    assert entry["needs_review"] == [] and entry["kp_mastery"]["1"]["score"] == .75
    assert entry["reassessments"][0]["id"] == "snapshot-1"
