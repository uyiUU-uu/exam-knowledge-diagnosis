"""复核失败可重试与并发裁决回归；仅临时仓储/SQL 替身。"""
import copy
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from api.routers import auth, grading
from grading import review_queue
from utils.auth import issue_token
from utils.grade_store import GradeStore
from utils.postgres_review_queue import PostgresReviewQueue


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTH_REQUIRED", "true")
    monkeypatch.setenv("AUTH_TOKEN_SECRET", "review-secret")
    monkeypatch.setattr(auth, "PATH", str(tmp_path / "users.json"))
    (tmp_path / "users.json").write_text(json.dumps({"users": {
        "teacher-a": {"role": "teacher"},
        "S001": {"role": "student", "class_id": "a", "teacher_id": "teacher-a", "approval_status": "approved"}},
        "classes": {"a": {"id": "a", "teacher_id": "teacher-a"}}}), encoding="utf-8")
    monkeypatch.setattr(review_queue, "_QUEUE_PATH", str(tmp_path / "queue.json"))
    app = FastAPI()
    app.include_router(grading.router)
    app.state.grade_store = GradeStore(str(tmp_path))
    app.state.review_queue = review_queue
    question = {"id": "CUSTOM1", "type": "single_choice", "answer": "A", "score": 4, "kp_id": 1}
    raw = {"objective": {"results": [{"question_id": "CUSTOM1", "qtype": "single_choice", "given": "B",
           "score": 0, "max_score": 4, "correct": 0, "needs_review": True}]},
           "question_snapshots": {"CUSTOM1": question}, "kp_mastery": {"1": {"score": .0}},
           "needs_review": [{"question_id": "CUSTOM1"}]}
    app.state.grade_store.save_exam("S001", raw, "exam_review")
    app.state.grader = SimpleNamespace(lookup=lambda qid: question if qid == "CUSTOM1" else None)
    review_queue.enqueue("S001", [{"question_id": "CUSTOM1", "qtype": "single_choice"}], "exam_review")
    app.state.review_id = review_queue.list_items()[0]["id"]
    instance = TestClient(app)
    instance.headers["Authorization"] = "Bearer " + issue_token("teacher-a", "teacher", "review-secret")
    return instance


def _request(client, verdict="partial", score=.75):
    return client.post("/api/review/decide", json={"item_id": client.app.state.review_id, "verdict": verdict, "score": score})


def test_score_save_failure_keeps_queue_pending_and_retry_succeeds(client, monkeypatch):
    store = client.app.state.grade_store
    actual = store.apply_review_decision
    calls = 0
    def fail_once(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("simulated disk failure")
        return actual(*args, **kwargs)
    monkeypatch.setattr(store, "apply_review_decision", fail_once)
    first = _request(client)
    assert first.status_code == 503 and "仍待处理" in first.json()["detail"]
    assert review_queue.list_items()[0]["status"] == "pending"
    assert _request(client).status_code == 200
    assert review_queue.list_items()[0]["status"] == "resolved"
    assert store.get_exam("S001", "exam_review")["objective"]["results"][0]["score"] == 3


def test_unsuccessful_score_update_never_resolves_queue(client, monkeypatch):
    monkeypatch.setattr(client.app.state.grade_store, "apply_review_decision", lambda *args: False)
    assert _request(client).status_code == 409
    assert review_queue.list_items()[0]["status"] == "pending"


def test_queue_save_failure_preserves_saved_grade_and_can_retry_idempotently(client, monkeypatch):
    actual = review_queue.decide
    calls = 0
    def fail_once(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("simulated queue write failure")
        return actual(*args, **kwargs)
    monkeypatch.setattr(review_queue, "decide", fail_once)
    response = _request(client)
    assert response.status_code == 503 and "成绩已保存" in response.json()["detail"]
    store = client.app.state.grade_store
    assert store.get_exam("S001", "exam_review")["objective"]["results"][0]["score"] == 3
    assert review_queue.list_items()[0]["status"] == "pending"
    assert _request(client).status_code == 200
    entry = store.get_exam("S001", "exam_review")
    assert entry["kp_mastery"]["1"]["weight"] == 1
    assert len(store.list_all()["S001"]) == 1


def test_json_queue_disk_failure_keeps_persisted_item_pending(client, monkeypatch):
    save = review_queue._save
    calls = 0
    def fail_once(data):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("simulated atomic file save failure")
        return save(data)
    monkeypatch.setattr(review_queue, "_save", fail_once)
    assert _request(client).status_code == 503
    assert review_queue.list_items()[0]["status"] == "pending"
    assert _request(client).status_code == 200
    assert review_queue.list_items()[0]["status"] == "resolved"


def test_concurrent_api_decisions_do_not_overwrite_each_other(client):
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda verdict: _request(client, verdict), ["correct", "wrong"]))
    assert sorted(response.status_code for response in results) == [200, 409]
    item = review_queue.list_items()[0]
    entry = client.app.state.grade_store.get_exam("S001", "exam_review")
    assert item["status"] == "resolved"
    assert entry["objective"]["results"][0]["score"] == (4 if item["verdict"] == "correct" else 0)


def test_invalid_review_verdict_never_updates_grade(client):
    response = _request(client, "unexpected")
    assert response.status_code == 422
    assert review_queue.list_items()[0]["status"] == "pending"


def test_manual_review_marks_model_stale_without_optional_merge(client):
    client.app.state.model_metadata = {"version": "previous", "stale": False}
    client.app.state._data_mutation_revision = 0
    assert _request(client).status_code == 200
    assert client.app.state.model_metadata["stale"] is True
    assert client.app.state.model_update_pending is True
    assert client.app.state._data_mutation_revision == 1


def test_json_backend_rejects_second_decision_atomically(client):
    item_id = client.app.state.review_id
    review_queue.decide(item_id, "correct")
    with pytest.raises(ValueError):
        review_queue.decide(item_id, "wrong")
    assert review_queue.get_item(item_id)["verdict"] == "correct"


def test_optional_diagnosis_merge_failure_does_not_mask_completed_review(client, monkeypatch):
    def failed_merge(*args, **kwargs):
        raise HTTPException(503, "诊断证据暂未落盘，请联系管理员同步")
    monkeypatch.setattr(grading, "_merge_record", failed_merge)
    response = client.post("/api/review/decide", json={"item_id": client.app.state.review_id,
        "verdict": "partial", "score": .75, "merge_to_diagnosis": True})
    assert response.status_code == 200 and response.json()["grade_updated"]
    assert response.json()["merged_to_diagnosis"] == 0 and "暂未落盘" in response.json()["diagnosis_merge_skipped_reason"]
    assert review_queue.list_items()[0]["status"] == "resolved"


class QueueCursor:
    def __init__(self, connection):
        self.connection = connection
        self.rowcount = 0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def execute(self, query, args):
        self.connection.queries.append(query)
        if query.startswith("SELECT payload,status"):
            self.row = (copy.deepcopy(self.connection.item), self.connection.item["status"])
        elif query.startswith("UPDATE review_items"):
            assert "AND status='pending'" in query
            self.rowcount = int(self.connection.item["status"] == "pending")
            if self.rowcount:
                self.connection.item = json.loads(args[0])
        else:
            raise AssertionError("Unexpected SQL: " + query)

    def fetchone(self):
        return self.row


class QueueConnection:
    def __init__(self):
        self.item = {"id": "R1", "student_id": "1", "question_id": "Q1", "status": "pending"}
        self.queries = []
        self.rollbacks = 0

    def cursor(self):
        return QueueCursor(self)

    def commit(self):
        pass

    def rollback(self):
        self.rollbacks += 1


def test_postgres_backend_locks_row_and_rejects_resolved_update(monkeypatch):
    connection = QueueConnection()
    monkeypatch.setitem(sys.modules, "psycopg", SimpleNamespace(connect=lambda url: connection))
    queue = PostgresReviewQueue("fake-database")
    with ThreadPoolExecutor(max_workers=2) as pool:
        def decide(verdict):
            try:
                return queue.decide("R1", verdict)["verdict"]
            except ValueError:
                return "rejected"
        results = list(pool.map(decide, ["correct", "wrong"]))
    assert results.count("rejected") == 1
    assert connection.item["verdict"] == next(result for result in results if result != "rejected")
    assert any("FOR UPDATE" in query for query in connection.queries)
