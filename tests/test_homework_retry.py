"""Homework retries preserve saved practice without claiming atomic commits."""
import copy
import json
import threading

import pytest

from utils.homework_manager import HomeworkManager
from utils.homework_submission import homework_submission_id
from utils.postgres_homework_manager import PostgresHomeworkManager
from utils.progress_tracker import ProgressTracker


class HomeworkConnection:
    def __init__(self, row):
        self.row = row
        self.staged = None
        self.fail_update = False
        self.rollbacks = 0
    def cursor(self):
        return HomeworkCursor(self)
    def commit(self):
        if self.staged is not None:
            self.row = self.staged
            self.staged = None
    def rollback(self):
        self.staged = None
        self.rollbacks += 1


class HomeworkCursor:
    def __init__(self, conn):
        self.conn = conn
    def __enter__(self):
        return self
    def __exit__(self, *args):
        pass
    def execute(self, query, args=()):
        if query.startswith("UPDATE homeworks"):
            if self.conn.fail_update:
                self.conn.fail_update = False
                raise OSError("synthetic homework database failure")
            self.conn.staged = json.loads(args[0])
    def fetchone(self):
        return (copy.deepcopy(self.conn.row),)
    def fetchall(self):
        return [(copy.deepcopy(self.conn.row),)]


@pytest.fixture(params=["json", "postgres-contract"])
def manager(request, tmp_path):
    if request.param == "json":
        store = HomeworkManager(str(tmp_path / "homework"))
        task = store.create("Synthetic retry", ["Q001", "Q002"])
    else:
        store = object.__new__(PostgresHomeworkManager)
        store._lock = threading.RLock()
        task = {"id": "HW_retry", "title": "Synthetic retry", "question_ids": ["Q001", "Q002"],
                "target": "all", "deadline": "", "created_at": "2026-01-01T00:00:00", "submissions": {}}
        store.conn = HomeworkConnection(copy.deepcopy(task))
    return store, task["id"]


class FailSecondQuestion:
    """Use the real tracker contract, including persistent submission IDs."""
    def __init__(self, tracker):
        self.tracker = tracker
        self.calls = 0
        self.ids = []
    def add_practice(self, student_id, question_id, kp_ids, correct, duration_sec=0,
                     student_answer=None, submission_id=None):
        assert submission_id and submission_id.startswith("homework:")
        self.ids.append(submission_id)
        self.calls += 1
        if self.calls == 2:
            raise OSError("synthetic second-question failure")
        return self.tracker.add_practice(student_id, question_id, kp_ids, correct, duration_sec,
                                         student_answer=student_answer, submission_id=submission_id)


def test_second_question_failure_then_retry_adds_time_and_evidence_once(manager, tmp_path):
    store, hw_id = manager
    tracker = ProgressTracker(str(tmp_path / "practice"))
    fail_once = FailSecondQuestion(tracker)
    answers = {"Q001": "A", "Q002": "C"}
    with pytest.raises(OSError):
        store.submit(hw_id, 1, answers, fail_once, 120)
    assert not store.get_detail(hw_id, student_id=1)["submissions"]
    assert len(store.get_pending(1)["pending"]) == 1
    assert len(tracker.data["records"]) == 1
    assert sum(tracker.data["study_time"]["1"].values()) == 60

    result = store.submit(hw_id, 1, answers, fail_once, 120)
    assert result["score"] == 2
    assert len(tracker.data["records"]) == 2
    assert sum(tracker.data["study_time"]["1"].values()) == 120
    assert fail_once.ids[0] == fail_once.ids[2]
    assert fail_once.ids[1] == fail_once.ids[3]
    assert len(store.get_pending(1)["done"]) == 1
    # A response retry with a larger displayed duration still reuses evidence.
    store.submit(hw_id, 1, answers, tracker, 240)
    assert len(tracker.data["records"]) == 2
    assert sum(tracker.data["study_time"]["1"].values()) == 120

    store.submit(hw_id, 1, {"Q001": "B", "Q002": "C"}, tracker, 60)
    assert len(tracker.data["records"]) == 4
    assert sum(tracker.data["study_time"]["1"].values()) == 180
    assert len({record["submission_id"] for record in tracker.data["records"]}) == 4
    assert store.get_detail(hw_id, student_id=1)["submissions"]["1"]["score"] == 1


def test_final_homework_write_failure_stays_pending_and_retries_existing_evidence(manager, tmp_path, monkeypatch):
    store, hw_id = manager
    tracker = ProgressTracker(str(tmp_path / "practice"))
    answers = {"Q001": "A", "Q002": "C"}
    if isinstance(store, HomeworkManager):
        save = store._save
        def fail_save():
            raise OSError("synthetic JSON homework write failure")
        monkeypatch.setattr(store, "_save", fail_save)
    else:
        store.conn.fail_update = True
    with pytest.raises(OSError):
        store.submit(hw_id, 1, answers, tracker, 120)
    assert not store.get_detail(hw_id, student_id=1)["submissions"]
    assert len(store.get_pending(1)["pending"]) == 1
    assert len(tracker.data["records"]) == 2
    if isinstance(store, HomeworkManager):
        assert not HomeworkManager(str(tmp_path / "homework")).get_detail(hw_id, student_id=1)["submissions"]
        monkeypatch.setattr(store, "_save", save)
    else:
        assert store.conn.rollbacks == 1
    assert store.submit(hw_id, 1, answers, tracker, 120)["score"] == 2
    assert len(tracker.data["records"]) == 2
    assert sum(tracker.data["study_time"]["1"].values()) == 120


def test_submission_identity_is_short_deterministic_and_order_independent():
    first = homework_submission_id("HW1", "S001", "Q001", {"Q001": "A", "Q002": "C"})
    assert first == homework_submission_id("HW1", 1, "Q001", {"Q002": "C", "Q001": "A"})
    assert len(first) == 73 and first.startswith("homework:")
    assert "S001" not in first and "Q001" not in first


@pytest.mark.parametrize("hw_id,sid,qid,answers", [
    ("HW2", 1, "Q001", {"Q001": "A"}),
    ("HW1", 2, "Q001", {"Q001": "A"}),
    ("HW1", 1, "Q002", {"Q001": "A"}),
    ("HW1", 1, "Q001", {"Q001": "B"}),
])
def test_changed_homework_student_question_or_answers_create_new_event(hw_id, sid, qid, answers):
    assert homework_submission_id(hw_id, sid, qid, answers) != homework_submission_id("HW1", 1, "Q001", {"Q001": "A"})
