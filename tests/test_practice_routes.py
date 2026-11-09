"""Practice entry integration with isolated account, exam and exposure stores."""
import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.routers import auth, practice
from data.data_processor import DataProcessor
from knowledge_graph.kg_builder import KnowledgeGraph
from utils import exposure_log, recommender
from utils.auth import issue_token
from utils.exam_sessions import ExamSessionStore
from utils.grade_store import GradeStore
from utils.progress_tracker import ProgressTracker
from utils.question_bank import QUESTIONS

SECRET = "isolated-practice-route-secret"


def headers(user="S001", role="student"):
    return {"Authorization": "Bearer " + issue_token(user, role, SECRET)}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTH_REQUIRED", "true")
    monkeypatch.setenv("AUTH_TOKEN_SECRET", SECRET)
    monkeypatch.setattr(auth, "PATH", str(tmp_path / "users.json"))
    accounts = {"users": {"S001": {"role": "student", "teacher_id": "t1", "class_id": "a"},
                          "S002": {"role": "student", "teacher_id": "t2", "class_id": "b"}},
                "classes": {"a": {"id": "a", "teacher_id": "t1"}, "b": {"id": "b", "teacher_id": "t2"}}}
    (tmp_path / "users.json").write_text(json.dumps(accounts), encoding="utf-8")
    monkeypatch.setattr(exposure_log, "_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(exposure_log, "LOG_PATH", str(tmp_path / "exposure.jsonl"))
    monkeypatch.setattr(recommender, "_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(recommender, "_POLICY_PATH", str(tmp_path / "policy.json"))
    app = FastAPI()
    app.include_router(practice.router)
    kg = KnowledgeGraph()
    kg.build_graph()
    app.state.kg = kg
    app.state.data_processor = DataProcessor(kg.max_id)
    app.state.tracker = ProgressTracker(str(tmp_path))
    app.state.grade_store = GradeStore(str(tmp_path))
    app.state.exam_sessions = ExamSessionStore(str(tmp_path))
    app.state.model_ready = False
    app.state.device = "cpu"
    session = app.state.exam_sessions.create("一次考试", owner_id="t1")
    app.state.session_id = session["id"]
    app.state.grade_store.save_exam("S001", {"kp_mastery": {"8": {"score": .1}}, "needs_review": []}, session["id"])
    return TestClient(app)


@pytest.mark.parametrize("path", ["/api/questions", "/api/ladder", "/api/recommend/practice/1"])
def test_practice_reads_require_login(client, path):
    assert client.get(path).status_code == 401


def test_question_supply_is_answerable_without_answers_or_analysis(client):
    response = client.get("/api/questions?kp_id=8&difficulty=入门&limit=3", headers=headers())
    assert response.status_code == 200
    data = response.json()
    assert data["count"] == len(data["questions"]) > 0
    for item in data["questions"]:
        assert item["kp_id"] == 8 and item["difficulty"] == "入门"
        assert item["stem"] and item["options"] and item["item_key"] == "practice:" + item["id"]
        assert not practice._PRIVATE_FIELDS.intersection(item)


@pytest.mark.parametrize("query", ["limit=0", "limit=101", "difficulty=错误档位", "kp_id=0"])
def test_invalid_question_filters_are_rejected(client, query):
    assert client.get("/api/questions?" + query, headers=headers()).status_code == 422


def test_unknown_knowledge_point_does_not_silently_return_unrelated_items(client):
    assert client.get("/api/questions?kp_id=99999", headers=headers()).status_code == 404


def test_question_supply_excludes_deleted_knowledge_points_before_sampling(client):
    client.app.state.kg.nodes = {8: client.app.state.kg.nodes[8]}
    data = client.get("/api/questions?limit=100", headers=headers()).json()
    assert data["count"] == sum(question["kp_id"] == 8 for question in QUESTIONS)
    assert all(item["kp_id"] == 8 for item in data["questions"])


def test_ladder_reports_real_question_counts(client):
    data = client.get("/api/ladder", headers=headers()).json()
    assert data["total"] == len(QUESTIONS)
    assert sum(item["total"] for item in data["detail"]) == len(QUESTIONS)
    assert all(item["complete"] == all(item["counts"].values()) for item in data["detail"])


def test_session_recommendation_uses_exam_evidence_and_scoped_app_history(client):
    state = client.app.state
    hard = next(question for question in QUESTIONS if question["kp_id"] == 8 and question["difficulty"] == "进阶")
    state.tracker.add_practice(1, "practice:" + hard["id"], [8], True)
    state.tracker.add_practice(2, "Q001", [2], False)
    url = f"/api/recommend/practice/S001?limit=4&session_id={state.session_id}"
    response = client.get(url, headers=headers())
    assert response.status_code == 200
    data = response.json()
    assert data["mastery_source"] == "session_grade_and_practice" and not data["cold_start"]
    assert data["session_id"] == state.session_id and data["ladder_start"]["8"] == "挑战"
    assert data["items"] and len(data["items"]) <= 4
    assert all(not practice._PRIVATE_FIELDS.intersection(item) for item in data["items"])
    assert all(item["item_key"].startswith("practice:") and item["options"] for item in data["items"])
    assert data["exposure_logged"] and exposure_log.tail(1)[0]["sid"] == "1"
    assert exposure_log.tail(1)[0]["session_id"] == state.session_id


def test_recommendations_cannot_read_other_student_or_teachers_exam(client):
    session = client.app.state.exam_sessions.create("他人创建", owner_id="t2")
    client.app.state.grade_store.save_exam("S001", {"kp_mastery": {"8": {"score": .1}}}, session["id"])
    assert client.get("/api/recommend/practice/2", headers=headers()).status_code == 403
    url = f"/api/recommend/practice/1?session_id={session['id']}"
    assert client.get(url, headers=headers("t1", "teacher")).status_code == 403
    assert exposure_log.tail() == []


def test_missing_exam_does_not_fall_back_to_another_exam_or_model(client):
    assert client.get("/api/recommend/practice/1?session_id=not-found", headers=headers()).status_code == 404
    session = client.app.state.exam_sessions.create("空考试", owner_id="t1")
    assert client.get(f"/api/recommend/practice/1?session_id={session['id']}", headers=headers()).status_code == 409


def test_cold_start_is_explicit_when_model_is_not_ready(client):
    data = client.get("/api/recommend/practice/1", headers=headers()).json()
    assert data["cold_start"] and data["mastery_source"] == "generic_prior"
    assert "暂无个人" in data["mastery_source_label"] and data["model_metadata"]["ready"] is False


def test_recommendations_use_verified_model_for_known_student(client):
    state = client.app.state
    state.model_ready = True
    state.data_processor.add_record("S001", "Q001", [8], 0)
    state.model = SimpleNamespace(get_student_mastery=lambda sid, kp_ids, device: [.2] * len(kp_ids))
    data = client.get("/api/recommend/practice/1", headers=headers()).json()
    assert data["mastery_source"] == "diagnosis_model" and not data["cold_start"]


@pytest.mark.parametrize("scene", ["practice_click", "prescription_click"])
def test_click_exposure_is_authorized_and_validates_item_source(client, scene):
    body = {"student_id": "S001", "scene": scene, "policy": "weighted_v1", "items": ["practice:Q001"]}
    assert client.post("/api/exposure", json=body).status_code == 401
    body["student_id"] = "S002"
    assert client.post("/api/exposure", json=body, headers=headers()).status_code == 403
    body["student_id"] = "S001"
    for item in ["exam:Q001", "practice:missing"]:
        body["items"] = [item]
        assert client.post("/api/exposure", json=body, headers=headers()).status_code == 422
    assert exposure_log.tail() == []
    body["items"] = ["practice:Q001"]
    assert client.post("/api/exposure", json=body, headers=headers()).json()["written"] == 1
    assert exposure_log.tail(1)[0]["sid"] == "1"


def test_real_app_registers_all_practice_entries(monkeypatch):
    from api.server import app
    monkeypatch.setenv("AUTH_REQUIRED", "true")
    paths = set(app.openapi()["paths"])
    assert {"/api/questions", "/api/ladder", "/api/recommend/practice/{student_id}", "/api/exposure"} <= paths
    real = TestClient(app)  # no lifespan: never initialize or mutate production stores
    for path in ["/api/questions", "/api/ladder", "/api/recommend/practice/1"]:
        assert real.get(path).status_code == 401
