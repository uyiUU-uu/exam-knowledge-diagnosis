"""Student session responses count only persisted practices from that exam."""
import copy
import threading

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.routers import auth, exam
from knowledge_graph.kg_builder import KnowledgeGraph
from utils.auth import issue_token
from utils.exam_sessions import ExamSessionStore
from utils.grade_store import GradeStore
from utils.progress_tracker import ProgressTracker


@pytest.fixture
def practice_app(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTH_REQUIRED", "true")
    monkeypatch.setenv("AUTH_TOKEN_SECRET", "isolated-session-practice-secret")
    monkeypatch.setattr(auth, "PATH", str(tmp_path / "users.json"))
    auth._save({"users": {
        "S001": {"role": "student", "teacher_id": "teacher", "class_id": "class", "approval_status": "approved"},
        "S002": {"role": "student", "teacher_id": "teacher", "class_id": "class", "approval_status": "approved"},
        "teacher": {"role": "teacher"}},
        "classes": {"class": {"id": "class", "teacher_id": "teacher"}}})
    kg = KnowledgeGraph()
    kg.build_graph()
    store = GradeStore(str(tmp_path))
    tracker = ProgressTracker(str(tmp_path))
    sessions = ExamSessionStore(str(tmp_path))
    first = sessions.create("first", owner_id="teacher")["id"]
    second = sessions.create("second", owner_id="teacher")["id"]
    empty = sessions.create("empty", owner_id="teacher")["id"]
    for sid, session_id, score in (("S001", first, 0.2), ("S002", first, 0.3), ("S001", second, 0.8)):
        store.save_exam(sid, {"kp_mastery": {"23": {"score": score}, "42": {"score": 0.1}},
                             "objective": {"results": [{"question_id": "exam-only", "correct": 0,
                                                          "score": 0, "max_score": 1}]},
                             "answer_records": [{"question_raw_id": "exam-only", "correct": 0}]}, session_id)
    for sid, session_id, count in (("S001", first, 3), ("S002", first, 2), ("S001", second, 4)):
        for index in range(count):
            identifier = f"{sid}:{session_id}:{index}"
            tracker.add_practice(int(sid[1:]), f"practice-{index}", [23], True, 30,
                                 student_answer="A", submission_id=identifier)
            store.apply_practice_result(session_id, sid, 23, True, f"practice-{index}", identifier)
    # An unrelated tracker record has no exam ownership and must not inflate a
    # session's persisted practice count. Exam objective records are also excluded.
    tracker.add_practice(1, "unscoped-tracker-record", [42], True, 20, submission_id="unscoped")
    app = FastAPI()
    app.include_router(exam.router)
    app.state.kg, app.state.grade_store, app.state.exam_sessions = kg, store, sessions
    app.state.tracker, app.state._train_lock = tracker, threading.Lock()
    with TestClient(app) as client:
        yield client, store, tracker, first, second, empty


def headers(sid="S001", role="student"):
    return {"Authorization": "Bearer " + issue_token(sid, role, "isolated-session-practice-secret")}


def student_url(session, sid="S001"):
    return f"/api/exam-sessions/{session}/students/{sid}/diagnosis"


def test_student_count_uses_only_that_exam_and_retains_baseline(practice_app):
    client, store, tracker, first, second, _ = practice_app
    before = copy.deepcopy(store.get_exam("S001", first))
    response = client.get(student_url(first), headers=headers())
    assert response.status_code == 200
    result = response.json()
    assert result["practice_total"] == 3
    assert result["student_id"] == "S001"
    assert len(result["progress_compare"]) == 1
    assert result["progress_compare"][0]["baseline"] == 0.2
    assert result["progress_compare"][0]["practice_count"] == 3
    assert result["evidence_metadata"]["evidence_count"] == 4
    assert "students" not in result
    assert "owner_id" not in result["session"]
    assert store.get_exam("S001", first) == before
    assert client.get(student_url(second), headers=headers()).json()["practice_total"] == 4
    assert len(tracker.data["records"]) == 10


def test_teacher_total_equals_visible_student_session_counts(practice_app):
    client, _, _, first, _, _ = practice_app
    response = client.get(f"/api/exam-sessions/{first}/diagnosis", headers=headers("teacher", "teacher"))
    assert response.status_code == 200
    result = response.json()
    assert result["practice_total"] == 5
    assert {student["student_id"]: student["practice_total"] for student in result["students"]} == {"S001": 3, "S002": 2}


def test_student_cannot_access_another_students_practice_count(practice_app):
    client, _, _, first, _, _ = practice_app
    assert client.get(student_url(first, "S002"), headers=headers()).status_code == 403
    assert client.get(student_url(first, "S002"), headers=headers("S002")).json()["practice_total"] == 2
    assert client.get(student_url(first)).status_code == 401


def test_ungraded_session_does_not_fall_back_to_other_exam_counts(practice_app):
    client, _, _, _, _, empty = practice_app
    assert client.get(student_url(empty), headers=headers()).status_code == 409


def test_reassessment_retains_count_and_original_exam_baseline(practice_app):
    client, store, _, first, _, _ = practice_app
    before = copy.deepcopy(store.get_exam("S001", first))
    response = client.post(f"/api/exam-sessions/{first}/students/S001/reassess", headers=headers(),
                           json={"student_id": "S001", "min_practice_count": 3})
    assert response.status_code == 200
    assert response.json()["practice_total"] == 3
    result = client.get(student_url(first), headers=headers()).json()
    assert result["practice_total"] == 3
    assert result["reassessments"][0]["practice_total"] == 3
    after = store.get_exam("S001", first)
    assert after["kp_mastery"] == before["kp_mastery"]
    assert after["objective"] == before["objective"]
    assert after["answer_records"] == before["answer_records"]


def test_exam_without_practice_has_zero_count(practice_app):
    client, store, _, _, _, empty = practice_app
    store.save_exam("S001", {"kp_mastery": {"23": {"score": 0.2}}, "answer_records": [{"correct": 0}]}, empty)
    result = client.get(student_url(empty), headers=headers()).json()
    assert result["practice_total"] == 0
    assert result["progress_compare"] == []
