"""Legacy review must keep its own report, authorization and question evidence.

JSON uses temporary files; PostgreSQL uses a SQL contract connection and does
not connect to a database. The live acceptance tool covers actual SQL separately.
"""
import copy
import json
import threading
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.routers import auth, grading
from grading import review_queue
from utils.auth import issue_token
from utils.grade_store import GradeStore
from utils.postgres_grade_store import PostgresGradeStore


class GradeConnection:
    """Keep multiple report rows so a missing exact filter fails behavior tests."""

    def __init__(self):
        self.rows = []

    def cursor(self):
        return GradeCursor(self)

    def commit(self):
        pass

    def rollback(self):
        pass


class GradeCursor:
    def __init__(self, connection):
        self.connection = connection
        self.row = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def execute(self, query, args):
        rows = self.connection.rows
        if query.startswith(("SELECT pg_advisory_xact_lock", "INSERT INTO students")):
            return
        if query.startswith("INSERT INTO grade_reports"):
            rows.append(json.loads(args[-1]))
            return
        if query.startswith("SELECT report FROM grade_reports"):
            candidates = [row for row in rows if row["student_id"] == args[0]]
            if "session_id IS NOT DISTINCT FROM %s" in query or "session_id=%s" in query:
                candidates = [row for row in candidates if row["session_id"] == args[1]]
            self.row = (copy.deepcopy(candidates[-1]),) if candidates else None
            return
        if query.startswith("UPDATE grade_reports"):
            assert "session_id IS NOT DISTINCT FROM %s" in query
            for index in reversed(range(len(rows))):
                if rows[index]["student_id"] == args[1] and rows[index]["session_id"] == args[2]:
                    rows[index] = json.loads(args[0])
                    return
            raise AssertionError("No matching report to replace")
        raise AssertionError("Unexpected SQL: " + query)

    def fetchone(self):
        return self.row


@pytest.fixture(params=["json", "postgres-contract"])
def store(request, tmp_path):
    if request.param == "json":
        return GradeStore(str(tmp_path / "grades"))
    backend = object.__new__(PostgresGradeStore)
    backend._conn = GradeConnection()
    backend._lock = threading.RLock()
    return backend


def raw_report(kp, *, owner=None):
    report = {
        "objective": {"results": [{"question_id": "SHARED_Q", "qtype": "single_choice",
                                    "given": "B", "correct": 0, "score": 0,
                                    "max_score": 4, "needs_review": True}]},
        "question_snapshots": {"SHARED_Q": {"id": "SHARED_Q", "type": "single_choice",
                                             "answer": "A", "kp_id": kp, "score": 4}},
        "kp_mastery": {str(kp): {"score": 0}},
        "needs_review": [{"question_id": "SHARED_Q"}],
    }
    if owner:
        report["scan_source"] = {"confirmed_by": owner}
    return report


def test_exact_none_reads_legacy_while_ordinary_none_still_reads_latest(store):
    store.save_exam("S001", raw_report(1), None)
    store.save_exam("S001", raw_report(2), "named")
    assert store.get_exam("S001")["session_id"] == "named"
    assert store.get_exam_exact("S001", None)["session_id"] is None
    assert store.get_exam_exact("S001", "named")["session_id"] == "named"
    assert store.get_exam_exact("S001", "missing") is None
    assert store.get_exam_exact("S002", None) is None
    store.save_exam("S001", raw_report(3), None)
    assert set(store.get_exam_exact("S001", None)["kp_mastery"]) == {"3"}
    assert set(store.get_exam_exact("S001", "named")["kp_mastery"]) == {"2"}


def test_legacy_and_named_review_updates_stay_in_their_exact_reports(store):
    store.save_exam("S001", raw_report(1), None)
    store.save_exam("S001", raw_report(2), "named")
    named_before = copy.deepcopy(store.get_exam_exact("S001", "named"))
    assert store.apply_review_decision("S001", "SHARED_Q", "correct", session_id=None)
    legacy = store.get_exam_exact("S001", None)
    assert legacy["objective"]["results"][0]["score"] == 4
    assert set(legacy["kp_mastery"]) == {"1"}
    assert store.get_exam_exact("S001", "named") == named_before
    legacy_before = copy.deepcopy(legacy)
    assert store.apply_review_decision("S001", "SHARED_Q", "partial", .5, "named")
    assert store.get_exam_exact("S001", "named")["objective"]["results"][0]["score"] == 2
    assert store.get_exam_exact("S001", None) == legacy_before


def test_missing_legacy_review_cannot_fall_back_to_a_named_report(store):
    store.save_exam("S001", raw_report(2), "named")
    before = copy.deepcopy(store.get_exam("S001"))
    assert store.get_exam_exact("S001", None) is None
    assert not store.apply_review_decision("S001", "SHARED_Q", "correct", session_id=None)
    assert store.get_exam("S001") == before


@pytest.fixture
def client(store, tmp_path, monkeypatch):
    monkeypatch.setenv("AUTH_REQUIRED", "true")
    monkeypatch.setenv("AUTH_TOKEN_SECRET", "exact-session-test-secret")
    monkeypatch.setattr(auth, "PATH", str(tmp_path / "users.json"))
    (tmp_path / "users.json").write_text(json.dumps({"users": {
        "teacher-a": {"role": "teacher"}, "teacher-b": {"role": "teacher"},
        "S001": {"role": "student", "class_id": "a", "teacher_id": "teacher-a",
                 "approval_status": "approved"}},
        "classes": {"a": {"id": "a", "teacher_id": "teacher-a"}}}), encoding="utf-8")
    monkeypatch.setattr(review_queue, "_QUEUE_PATH", str(tmp_path / "queue.json"))
    app = FastAPI()
    app.include_router(grading.router)
    app.state.grade_store = store
    app.state.review_queue = review_queue
    app.state.grader = SimpleNamespace(lookup=lambda _qid: None)
    instance = TestClient(app)
    instance.headers["Authorization"] = "Bearer " + issue_token(
        "teacher-a", "teacher", "exact-session-test-secret")
    return instance


def enqueue_legacy():
    review_queue.enqueue("S001", [{"question_id": "SHARED_Q", "qtype": "single_choice"}], None)
    return review_queue.list_items()[0]["id"]


def seed_mixed(store):
    store.save_exam("S001", raw_report(1, owner="teacher-a"), None)
    store.save_exam("S001", raw_report(2, owner="teacher-b"), "named")


def test_legacy_review_visibility_uses_legacy_scan_owner(client, store):
    seed_mixed(store)
    item_id = enqueue_legacy()
    response = client.get("/api/review/queue")
    assert response.status_code == 200
    assert [item["id"] for item in response.json()["items"]] == [item_id]


def test_legacy_api_review_uses_its_snapshot_and_preserves_named_grade(client, store, monkeypatch):
    seed_mixed(store)
    item_id = enqueue_legacy()
    named_before = copy.deepcopy(store.get_exam_exact("S001", "named"))
    merged = []

    def merge(_request, evidence, session_id=None):
        merged.append((copy.deepcopy(evidence), session_id))
        return True, None

    monkeypatch.setattr(grading, "_merge_record", merge)
    response = client.post("/api/review/decide", json={"item_id": item_id, "verdict": "correct",
                                                     "merge_to_diagnosis": True})
    assert response.status_code == 200
    assert response.json()["grade_updated"] and response.json()["merged_to_diagnosis"] == 1
    assert merged[0][0]["kp_ids"] == [1] and merged[0][1] is None
    assert store.get_exam_exact("S001", None)["objective"]["results"][0]["score"] == 4
    assert store.get_exam_exact("S001", "named") == named_before
    assert review_queue.get_item(item_id)["status"] == "resolved"


def test_missing_legacy_api_review_leaves_named_report_and_queue_unchanged(client, store):
    store.save_exam("S001", raw_report(2, owner="teacher-a"), "named")
    item_id = enqueue_legacy()
    before = copy.deepcopy(store.get_exam("S001"))
    response = client.post("/api/review/decide", json={"item_id": item_id, "verdict": "correct"})
    assert response.status_code == 409
    assert store.get_exam("S001") == before
    assert review_queue.get_item(item_id)["status"] == "pending"
