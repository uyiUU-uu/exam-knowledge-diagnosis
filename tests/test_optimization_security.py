"""HTTP 权限边界与考试复测回归：所有仓储只写 pytest 临时目录。"""
import copy
import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.routers import auth, exam
from utils.auth import issue_token
from utils.exam_sessions import ExamSessionStore
from utils.grade_store import GradeStore
from utils.homework_manager import HomeworkManager
from utils.postgres_homework_manager import PostgresHomeworkManager
from utils.remediation_tasks import RemediationTasks


SECRET = "optimization-tests-secret"


def headers(user_id="S001", role="student"):
    return {"Authorization": "Bearer " + issue_token(user_id, role, SECRET)}


class Tracker:
    def add_practice(self, *args, **kwargs):
        pass


class PaperBank:
    class PaperNotFound(Exception):
        pass

    WEAK_THRESHOLD = 0.4

    def __init__(self):
        self.rows = [{"student_id": "S001", "score": {"got": 8, "full": 10}, "weak_kps": []},
                     {"student_id": "S002", "score": {"got": 2, "full": 10}, "weak_kps": []}]

    def list_papers(self):
        return [{"id": "paper"}]

    def paper_view(self, paper_id):
        return {"id": paper_id}

    def load_paper(self, paper_id):
        return {"id": paper_id, "title": "试卷"}

    def load_results(self, paper_id):
        return self.rows

    def latest_result(self, paper_id, student_id):
        return next((row for row in self.rows if row["student_id"] == student_id), None)

    def grade(self, paper_id, answers, student_id):
        return {"paper_id": paper_id, "student_id": student_id, "answers": answers}

    def save_result(self, result):
        self.rows.append(result)


@pytest.fixture
def secure_client(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTH_REQUIRED", "true")
    monkeypatch.setenv("AUTH_TOKEN_SECRET", SECRET)
    monkeypatch.setattr(auth, "PATH", str(tmp_path / "users.json"))
    accounts = {
        "users": {
            "teacher-a": {"role": "teacher"}, "teacher-b": {"role": "teacher"}, "new-teacher": {"role": "teacher"},
            "admin": {"role": "admin"},
            "S001": {"role": "student", "teacher_id": "teacher-a", "class_id": "a", "approval_status": "approved"},
            "S002": {"role": "student", "teacher_id": "teacher-b", "class_id": "b", "approval_status": "approved"},
            "S003": {"role": "student", "teacher_id": "teacher-a", "class_id": "a", "approval_status": "pending"},
        },
        "classes": {"a": {"id": "a", "teacher_id": "teacher-a", "invite_code": "A"},
                    "b": {"id": "b", "teacher_id": "teacher-b", "invite_code": "B"}},
    }
    (tmp_path / "users.json").write_text(json.dumps(accounts), encoding="utf-8")
    app = FastAPI()
    app.include_router(auth.router)
    app.include_router(exam.router)
    app.state.exam_sessions = ExamSessionStore(str(tmp_path))
    app.state.grade_store = GradeStore(str(tmp_path))
    app.state.hw_manager = HomeworkManager(str(tmp_path))
    app.state.paper_bank = PaperBank()
    app.state.kg = None
    app.state.tracker = Tracker()
    app.state.data_processor = None
    session_a = app.state.exam_sessions.create("甲班考试", owner_id="teacher-a")
    session_b = app.state.exam_sessions.create("乙班考试", owner_id="teacher-b")
    app.state.grade_store.save_exam("1", {"kp_mastery": {"1": {"score": 0.2}}, "needs_review": []}, session_a["id"])
    app.state.grade_store.save_exam("S002", {"kp_mastery": {"1": {"score": 0.4}}, "needs_review": []}, session_b["id"])
    monkeypatch.setattr("utils.question_bank.get_question_by_id", lambda qid: {
        "id": qid, "kp_id": 1, "answer": "A", "analysis": "答案 A", "question": "题目"})
    app.state.hw_manager.create("甲班作业", ["Q001"], target="students:1", owner_id="teacher-a")
    app.state.hw_manager.create("乙班作业", ["Q001"], target="students:2", owner_id="teacher-b")
    app.state.session_a = session_a["id"]
    app.state.session_b = session_b["id"]
    return TestClient(app)


@pytest.mark.parametrize("path", ["/api/papers", "/api/paper/paper", "/api/paper/paper/result/S001",
    "/api/paper/paper/results", "/api/paper/paper/prescription/S001", "/api/homework/list",
    "/api/homework/pending/1", "/api/homework/HW001?student_id=1", "/api/error-patterns", "/api/my/exam-sessions"])
def test_anonymous_cannot_read_learning_data(secure_client, path):
    assert secure_client.get(path).status_code == 401


def test_student_sessions_only_include_own_graded_results(secure_client):
    response = secure_client.get("/api/my/exam-sessions", headers=headers())
    assert response.status_code == 200
    payload = response.json()
    assert payload["latest_session_id"] == secure_client.app.state.session_a
    assert [row["id"] for row in payload["sessions"]] == [secure_client.app.state.session_a]
    assert payload["sessions"][0]["student_id"] == "1"
    assert "owner_id" not in payload["sessions"][0]
    assert secure_client.get("/api/my/exam-sessions", headers=headers("S003")).status_code == 403
    assert secure_client.get("/api/my/exam-sessions", headers=headers("teacher-a", "teacher")).status_code == 403


def test_empty_student_session_list_is_valid(secure_client, monkeypatch):
    monkeypatch.setattr(auth, "student_is_approved", lambda sid: sid == "S004")
    payload = secure_client.get("/api/my/exam-sessions", headers=headers("S004")).json()
    assert payload == {"sessions": [], "latest_session_id": None}


@pytest.mark.parametrize("path", ["/api/paper/paper/result/S002", "/api/paper/paper/prescription/S002",
    "/api/homework/pending/2", "/api/homework/HW002?student_id=2"])
def test_student_cannot_read_other_student(secure_client, path):
    assert secure_client.get(path, headers=headers()).status_code == 403


def test_teacher_without_class_has_no_student_access(secure_client):
    assert not auth.teacher_can_access_student("new-teacher", "S001")
    assert secure_client.get("/api/paper/paper/result/S001", headers=headers("new-teacher", "teacher")).status_code == 403
    assert secure_client.get("/api/paper/paper/results", headers=headers("new-teacher", "teacher")).json()["students"] == []


def test_teacher_class_statistics_and_homework_are_scoped(secure_client):
    teacher = headers("teacher-a", "teacher")
    assert secure_client.get("/api/paper/paper/results", headers=teacher).json()["students"] == [{"student_id": "S001", "got": 8, "full": 10}]
    assert [row["id"] for row in secure_client.get("/api/homework/list", headers=teacher).json()["homeworks"]] == ["HW001"]
    assert secure_client.get("/api/homework/HW002", headers=teacher).status_code == 403
    assert secure_client.get("/api/homework/list", headers=headers()).status_code == 403


def test_teacher_registration_requires_configured_invitation(secure_client, monkeypatch):
    monkeypatch.delenv("TEACHER_INVITE_CODE", raising=False)
    body = {"user_id": "unsolicited-teacher", "password": "password123", "role": "teacher"}
    assert secure_client.post("/api/auth/register", json=body).status_code == 403
    monkeypatch.setenv("TEACHER_INVITE_CODE", "VALID")
    assert secure_client.post("/api/auth/register", json=body).status_code == 403
    body["invite_code"] = "VALID"
    assert secure_client.post("/api/auth/register", json=body).status_code == 200


def test_student_cannot_gain_demo_teacher_privileges_with_token(secure_client, monkeypatch):
    monkeypatch.setenv("AUTH_REQUIRED", "false")
    assert secure_client.get("/api/homework/list", headers=headers()).status_code == 403
    assert secure_client.get("/api/homework/list", headers={"Authorization": "Bearer broken"}).status_code == 401


def test_student_paper_submission_binds_identity(secure_client):
    own = secure_client.post("/api/paper/paper/submit", json={"answers": {}}, headers=headers())
    assert own.status_code == 200 and own.json()["student_id"] == "S001"
    assert secure_client.post("/api/paper/paper/submit", json={"student_id": "S002", "answers": {}}, headers=headers()).status_code == 403
    assert secure_client.post("/api/paper/paper/submit", json={"answers": {}}, headers=headers("teacher-a", "teacher")).status_code == 422


def test_homework_detail_only_returns_own_submission(secure_client):
    manager = secure_client.app.state.hw_manager
    hw = manager.data["homeworks"][0]
    hw["submissions"] = {"1": {"score": 1, "answers": {"Q001": "A"}}, "2": {"score": 0, "answers": {"Q001": "B"}}}
    detail = secure_client.get("/api/homework/HW001?student_id=1", headers=headers()).json()
    assert list(detail["submissions"]) == ["1"]
    assert "target" not in detail and "owner_id" not in detail
    assert "answer" not in detail["questions"][0] and "analysis" not in detail["questions"][0]
    assert secure_client.get("/api/homework/HW002?student_id=1", headers=headers()).status_code == 403


def test_teacher_all_target_is_fixed_to_approved_class(secure_client):
    response = secure_client.post("/api/homework", headers=headers("teacher-a", "teacher"), json={"title": "新作业", "question_ids": ["Q001"], "target": "all"})
    assert response.status_code == 200
    hw = secure_client.app.state.hw_manager._find(response.json()["id"])
    assert hw["target"] == "students:1" and hw["owner_id"] == "teacher-a"
    assert secure_client.post("/api/homework", headers=headers("teacher-a", "teacher"), json={"title": "越界", "question_ids": ["Q001"], "target": "students:2"}).status_code == 403


def test_targeted_homework_rejects_other_class_before_selecting_questions(secure_client):
    assert secure_client.post("/api/homework/targeted", headers=headers("teacher-a", "teacher"), json={"title": "越界", "student_ids": ["S002"], "kp_ids": [1]}).status_code == 403


def test_auto_paper_rejects_identity_or_publish_override_before_model_call(secure_client):
    assert secure_client.post("/api/auto-paper", headers=headers(), json={"student_id": "2"}).status_code == 403
    assert secure_client.post("/api/auto-paper", headers=headers(), json={"publish": True}).status_code == 403
    assert secure_client.post("/api/auto-paper", json={}).status_code == 401


def test_empty_exam_sessions_are_visible_only_to_owner(secure_client):
    state = secure_client.app.state
    own = state.exam_sessions.create("未批改考试", owner_id="teacher-a")
    legacy = state.exam_sessions.create("旧无归属考试")
    ids = [row["id"] for row in secure_client.get("/api/exam-sessions", headers=headers("teacher-a", "teacher")).json()["sessions"]]
    assert own["id"] in ids and legacy["id"] not in ids and state.session_b not in ids
    assert secure_client.get(f"/api/exam-sessions/{own['id']}/diagnosis", headers=headers("teacher-b", "teacher")).status_code == 403


def test_student_diagnosis_matches_normalized_id_and_is_individual(secure_client):
    state = secure_client.app.state
    state.grade_store.save_exam("S002", {"kp_mastery": {"2": {"score": .1}}, "needs_review": [{}]}, state.session_a)
    response = secure_client.get(f"/api/exam-sessions/{state.session_a}/students/S001/diagnosis", headers=headers())
    assert response.status_code == 200
    data = response.json()
    assert data["student_id"] == "1" and data["pending_review"] == 0 and data["status"] == "diagnosed"
    assert data["evidence_metadata"]["source"] == "session_grade_and_practice"
    assert "students" not in data and "owner_id" not in data["session"]
    assert secure_client.get(f"/api/exam-sessions/{state.session_a}/students/S002/diagnosis", headers=headers()).status_code == 403


def test_reassessment_preserves_original_baseline_and_saves_independent_snapshot(secure_client):
    state = secure_client.app.state
    for _ in range(3):
        state.grade_store.apply_practice_result(state.session_a, "1", 1, True, "Q001")
    before = copy.deepcopy(state.grade_store.get_exam("1", state.session_a)["kp_mastery"])
    response = secure_client.post(f"/api/exam-sessions/{state.session_a}/students/S001/reassess", headers=headers(), json={"student_id": "1", "min_practice_count": 3})
    assert response.status_code == 200
    after = state.grade_store.get_exam("1", state.session_a)
    assert after["kp_mastery"] == before
    assert after["kp_mastery"]["1"]["baseline_score"] == .2
    assert response.json()["progress_compare"][0]["delta"] > 0
    assert after["reassessments"][0]["id"] == response.json()["snapshot"]["id"]
    assert len(state.grade_store.list_all()["1"]) == 1
    reloaded = GradeStore(str(Path(state.grade_store.filepath).parent))
    assert reloaded.get_exam("1", state.session_a)["reassessments"][0]["mastery"]


@pytest.mark.parametrize("owner,scanner", [("teacher-b", None), ("teacher-a", "teacher-b")])
def test_individual_exam_routes_check_session_and_scanner_ownership(secure_client, owner, scanner):
    state = secure_client.app.state
    session = state.exam_sessions.create("归属边界", owner_id=owner)
    raw = {"kp_mastery": {"1": {"score": .2, "practice_count": 3}}, "needs_review": [],
           "scan_source": {"confirmed_by": scanner} if scanner else {}}
    state.grade_store.save_exam("S001", raw, session["id"])
    before = copy.deepcopy(state.grade_store.get_exam("S001", session["id"]))
    url = f"/api/exam-sessions/{session['id']}/students/1"
    teacher = headers("teacher-a", "teacher")
    assert secure_client.get(url + "/diagnosis", headers=teacher).status_code == 403
    assert secure_client.post(url + "/reassess", headers=teacher,
                              json={"student_id": "S001", "min_practice_count": 1}).status_code == 403
    assert state.grade_store.get_exam("S001", session["id"]) == before
    assert state.exam_sessions.get(session["id"])["status"] != "rechecked"
    assert secure_client.get(url + "/diagnosis", headers=headers()).status_code == 200
    response = secure_client.post(url + "/reassess", headers=headers(),
                                  json={"student_id": "S001", "min_practice_count": 1})
    assert response.status_code == 200 and "owner_id" not in response.json()["session"]


def test_pending_paper_scores_are_excluded_from_formal_class_average(secure_client):
    state = secure_client.app.state
    state.paper_bank.rows.append({"student_id": "S001", "score": {"got": None, "full": 10,
        "judged_got": 4, "judged_full": 5, "pending_count": 1}, "weak_kps": []})
    result = secure_client.get("/api/paper/paper/results", headers=headers("admin", "admin"))
    assert result.status_code == 200
    data = result.json()
    assert data["avg_score"] == 2 and data["full_score"] == 10
    assert data["scored_student_count"] == data["pending_student_count"] == 1
    assert next(row for row in data["students"] if row["student_id"] == "S001")["got"] is None


def test_all_pending_paper_scores_have_no_formal_average(secure_client):
    secure_client.app.state.paper_bank.rows = [{"student_id": "S001", "score": {
        "got": None, "full": 20, "pending_count": 1}, "weak_kps": []}]
    data = secure_client.get("/api/paper/paper/results", headers=headers("teacher-a", "teacher")).json()
    assert data["avg_score"] is None and data["full_score"] == 20
    assert data["pending_student_count"] == 1


def test_postgres_homework_filters_targets_and_other_submissions(monkeypatch):
    import threading
    from types import SimpleNamespace
    manager = object.__new__(PostgresHomeworkManager)
    manager._lock = threading.RLock()
    manager.conn = SimpleNamespace(commit=lambda: None, rollback=lambda: None)
    row = {"id": "HW1", "question_ids": [], "target": "students:S001", "owner_id": "teacher-a", "submissions": {"1": {"score": 1}, "2": {"score": 0}}}
    monkeypatch.setattr(manager, "_get", lambda hw_id, **kwargs: copy.deepcopy(row))
    assert manager.get_detail("HW1", student_id=1)["submissions"] == {"1": {"score": 1}}
    assert manager.get_detail("HW1", student_id=2) is None
    assert manager.submit("HW1", 2, {}, Tracker()) is None


def test_exam_session_created_through_api_persists_teacher_owner(secure_client):
    response = secure_client.post("/api/exam-sessions", headers=headers("teacher-a", "teacher"), json={"name": "新考试"})
    assert response.status_code == 200
    session = response.json()
    reloaded = ExamSessionStore(str(Path(secure_client.app.state.exam_sessions.path).parent))
    assert reloaded.get(session["id"])["owner_id"] == "teacher-a"


def test_teacher_homework_statistics_exclude_legacy_other_class_submissions(secure_client):
    secure_client.app.state.hw_manager.data["homeworks"][0]["submissions"] = {"1": {"score": 1}, "2": {"score": 0}}
    teacher = headers("teacher-a", "teacher")
    detail = secure_client.get("/api/homework/HW001", headers=teacher).json()
    assert list(detail["submissions"]) == ["1"]
    row = secure_client.get("/api/homework/list", headers=teacher).json()["homeworks"][0]
    assert row["submitted"] == 1 and row["avg_score"] == 1


def test_remediation_statistics_only_count_visible_students(tmp_path):
    tasks = RemediationTasks(str(tmp_path / "tasks.json"))
    plan = {"baseline": ["B1", "B2"], "training": ["T1"], "posttest": ["P1"]}
    tasks.start("S001", plan)
    tasks.start("S002", plan)
    assert tasks.teacher_stats(["1"])["created"] == 1
    assert tasks.teacher_stats([])["created"] == 0
    assert tasks.teacher_stats()["created"] == 2


def test_homework_accepts_account_student_id_format(secure_client):
    assert secure_client.get("/api/homework/HW001?student_id=S001", headers=headers()).status_code == 200
    response = secure_client.post("/api/homework/HW001/submit", headers=headers(), json={"student_id": "S001", "answers": {"Q001": "A"}})
    assert response.status_code == 200 and response.json()["score"] == 1


def test_remediation_duplicate_answer_does_not_reweight_stage(tmp_path):
    tasks = RemediationTasks(str(tmp_path / "tasks.json"))
    task = tasks.start("S001", {"baseline": ["B1", "B2"], "training": ["T1"], "posttest": ["P1"]})
    tasks.submit(task["id"], "B1", True)
    tasks.submit(task["id"], "B1", False)
    assert len(task["answers"]) == 1
    assert tasks.result(task["id"])["baseline_accuracy"] == 1
    tasks.submit(task["id"], "B2", False)
    assert task["stage"] == "training" and len(task["answers"]) == 2


def test_remediation_repeated_question_requires_each_stage_evidence(tmp_path):
    tasks = RemediationTasks(str(tmp_path / "tasks.json"))
    task = tasks.start("S001", {"baseline": ["Q1"], "training": ["Q1", "Q2"], "posttest": ["Q3"]})
    tasks.submit(task["id"], "Q1", True)
    tasks.submit(task["id"], "Q2", True)
    assert task["stage"] == "training"
    tasks.submit(task["id"], "Q1", True)
    assert task["stage"] == "posttest"
