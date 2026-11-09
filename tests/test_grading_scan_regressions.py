"""Regression coverage for scanned-paper points, review evidence and access."""
import threading
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from api.routers import grading
from grading import review_queue
from grading.grader import Grader
from grading.objective_grader import grade_choice, grade_judge, grade_fill
from utils.auth import issue_token
from utils.grade_store import GradeStore


class OfflineLLM:
    def is_available(self):
        return False


@pytest.fixture
def app_state(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTH_REQUIRED", "false")
    monkeypatch.setattr(review_queue, "_QUEUE_PATH", str(tmp_path / "queue.json"))
    questions = {
        "SCAN1": {"id": "SCAN1", "type": "single_choice", "answer": "A", "score": 5, "kp_id": 2},
        "SCAN2": {"id": "SCAN2", "type": "short_answer", "reference_answer": "循环", "score": 20, "kp_id": 3},
        "SCAN3": {"id": "SCAN3", "type": "programming", "score": 30, "kp_id": 4},
    }
    app = FastAPI()
    app.include_router(grading.router)
    app.state.grade_store = GradeStore(str(tmp_path))
    app.state.review_queue = review_queue
    app.state.grader = Grader(llm_client=OfflineLLM(), lookup=questions.get)
    app.state.kg = SimpleNamespace(get_kp_name=lambda kp: f"KP {kp}")
    app.state._grade_jobs = {}
    app.state._grade_jobs_lock = threading.Lock()
    app.state.data_processor = SimpleNamespace(student_map={"1": 1}, question_map={"SCAN1": 1},
                                               add_record=lambda *args: None)
    return app


@pytest.mark.parametrize("text", [
    "student_id,SCAN1,SCAN1\nS001,A,B",
    "student_id,SCAN1\nS001,A,B",
    "student_id,SCAN1\nS001",
    "student_id,SCAN1\n,A",
    "student_id,SCAN1\nS001,A\n1,B",
    "question,SCAN1\nS001,A",
])
def test_csv_rejects_ambiguous_shape(text):
    with pytest.raises(HTTPException):
        grading._parse_batch_csv(text)


def test_blank_cells_are_kept_and_reviewed(app_state, monkeypatch):
    monkeypatch.setattr(grading, "_build_class_excel", lambda *args: None)
    sid, qids, rows = grading._parse_batch_csv("student_id,SCAN1,SCAN2\nS001,A,\n")
    request = SimpleNamespace(app=app_state)
    grading._grade_batch_sync(sid, qids, rows, False, request=request)
    entry = app_state.state.grade_store.get_exam("S001")
    assert len(entry["short_answer"]) == 1
    assert entry["short_answer"][0]["pending"]
    assert entry["needs_review"][0]["question_id"] == "SCAN2"


def test_report_denominator_keeps_pending_and_question_points(app_state):
    client = TestClient(app_state)
    created = client.post("/api/grade/exam", json={"student_id": "S001", "answers": {"SCAN1": "A", "SCAN2": "", "SCAN3": ""}})
    assert created.status_code == 200
    result = client.get("/api/grade/report/S001").json()
    assert result["total_score"] == 5
    assert result["max_score"] == 55
    assert result["pending_total"] == 2
    assert result["accuracy"] == round(5 / 55, 4)
    assert "question_snapshots" not in result


def test_custom_question_review_uses_snapshot_and_updates_mastery(app_state):
    client = TestClient(app_state)
    client.post("/api/grade/exam", json={"student_id": "S001", "answers": {"SCAN2": ""}})
    # The live bank changes; immutable exam snapshot remains the grading basis.
    app_state.state.grader.lookup = lambda qid: None
    pending = review_queue.list_items()[0]
    decided = client.post("/api/review/decide", json={"item_id": pending["id"], "verdict": "partial", "score": .75, "merge_to_diagnosis": True})
    assert decided.status_code == 200, decided.text
    assert decided.json()["grade_updated"] is True
    assert decided.json()["merged_to_diagnosis"] == 0
    assert "试题尚未纳入" in decided.json()["diagnosis_merge_skipped_reason"]
    entry = app_state.state.grade_store.get_exam("S001")
    assert entry["kp_mastery"]["3"]["score"] == .75
    assert entry["needs_review"] == []
    assert client.get("/api/grade/report/S001").json()["total_score"] == 15
    assert client.post("/api/review/decide", json={"item_id": pending["id"], "verdict": "correct"}).status_code == 409


def test_repeated_review_replaces_evidence_not_accumulates(app_state):
    store = app_state.state.grade_store
    raw = app_state.state.grader.grade_submission("S001", {"SCAN1": "A"})
    store.save_exam("S001", raw)
    store.apply_review_decision("S001", "SCAN1", "wrong")
    entry = store.get_exam("S001")
    assert entry["kp_mastery"]["2"]["score"] == 0
    assert entry["kp_mastery"]["2"]["weight"] == 1
    store.apply_review_decision("S001", "SCAN1", "partial", .5)
    assert entry["kp_mastery"]["2"]["score"] == .5
    assert entry["kp_mastery"]["2"]["weight"] == 1


def test_unknown_question_does_not_save_a_fabricated_result(app_state):
    result = TestClient(app_state).post("/api/grade/exam", json={"student_id": "S001", "answers": {"missing": "A"}})
    assert result.status_code == 400
    assert not app_state.state.grade_store.list_all()


def test_review_correct_overrides_provisional_auto_score(app_state):
    review_queue.enqueue("S001", [{"question_id": "SCAN1", "auto_score": .2}])
    item = review_queue.list_items()[0]
    assert review_queue.decide(item["id"], "correct")["score"] == 1


@pytest.mark.parametrize("answer", ["A/B", "AB", "A 改 B", "Answer A", "A or B"])
def test_single_choice_ambiguous_marks_require_review(answer):
    result = grade_choice({"id": "Q", "type": "single_choice", "answer": "A"}, answer)
    assert result.needs_review and result.correct is None


def test_judge_does_not_guess_word_prefix_and_fill_requires_key():
    assert grade_judge({"id": "Q", "answer": "对"}, "True/False").needs_review
    assert grade_fill({"id": "Q", "answer": ""}, "2").needs_review


def _login(monkeypatch, role="teacher", subject="T1"):
    monkeypatch.setenv("AUTH_REQUIRED", "true")
    monkeypatch.setenv("AUTH_TOKEN_SECRET", "local-test-secret-long-enough")
    return {"Authorization": "Bearer " + issue_token(subject, role, "local-test-secret-long-enough")}


def test_grading_requires_teacher_and_job_owner(app_state, monkeypatch):
    client = TestClient(app_state)
    headers = _login(monkeypatch, "student", "S001")
    assert client.post("/api/grade/exam", headers=headers, json={"student_id": "S001", "answers": {"SCAN1": "A"}}).status_code == 403
    app_state.state._grade_jobs["J1"] = {"job_id": "J1", "owner_id": "T2", "result": {"private": True}}
    headers = _login(monkeypatch)
    assert client.get("/api/grade/batch/status/J1", headers=headers).status_code == 404
    assert client.get("/api/grade/status").status_code == 401


def test_report_and_queue_respect_student_scope(app_state, monkeypatch):
    from api.routers import auth
    monkeypatch.setattr(auth, "teacher_can_access_student", lambda teacher, sid: sid == "S001")
    headers = _login(monkeypatch)
    review_queue.enqueue("S002", [{"question_id": "SCAN1"}])
    client = TestClient(app_state)
    assert client.get("/api/grade/report/S002", headers=headers).status_code == 403
    result = client.get("/api/review/queue", headers=headers).json()
    assert result["items"] == [] and result["stats"]["total"] == 0
    assert client.post("/api/review/decide", headers=headers, json={"item_id": review_queue.list_items()[0]["id"], "verdict": "correct"}).status_code == 403
    assert review_queue.list_items()[0]["status"] == "pending"


def test_scan_owner_guard_even_for_legacy_teacher(app_state, monkeypatch):
    from api.routers import auth
    monkeypatch.setattr(auth, "teacher_can_access_student", lambda *args: True)
    raw = app_state.state.grader.grade_submission("S001", {"SCAN2": ""}, enqueue_review=True)
    raw["scan_source"] = {"confirmed_by": "T2", "job_id": "job-private"}
    app_state.state.grade_store.save_exam("S001", raw)
    client = TestClient(app_state)
    headers = _login(monkeypatch)
    assert client.get("/api/grade/report/S001", headers=headers).status_code == 403
    assert client.get("/api/review/queue", headers=headers).json()["items"] == []


def test_batch_multipart_first_row_uses_backend_csv_parser(app_state, monkeypatch):
    class ImmediateThread:
        def __init__(self, target, args, **kwargs):
            self.target, self.args = target, args
        def start(self):
            self.target(*self.args)
    monkeypatch.setattr(grading, "threading", SimpleNamespace(Thread=ImmediateThread))
    monkeypatch.setattr(grading, "_build_class_excel", lambda *args: None)
    client = TestClient(app_state)
    response = client.post("/api/grade/batch", data={"first_only": "true", "submit_to_diagnosis": "false"},
                           files={"file": ("answers.csv", 'student_id,SCAN1\nS001,"A"\nS002,B', "text/csv")})
    assert response.status_code == 200, response.text
    job = client.get("/api/grade/batch/status/" + response.json()["job_id"]).json()
    assert job["status"] == "done", job
    assert job["result"]["graded"] == 1
    assert app_state.state.grade_store.get_exam("S002") is None
