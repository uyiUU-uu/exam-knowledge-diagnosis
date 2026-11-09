"""教务导出与批改会话隔离：只使用临时仓储和模型替身。"""
import csv
import io
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.routers import auth, exam, grading, integration
from data.data_processor import DataProcessor
from utils.auth import issue_token
from utils.exam_sessions import ExamSessionStore
from utils.grade_store import GradeStore


SECRET = "integration-isolated-secret"


def _headers(uid="teacher-a", role="teacher"):
    return {"Authorization": "Bearer " + issue_token(uid, role, SECRET)}


def _rows(response):
    return list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTH_REQUIRED", "true")
    monkeypatch.setenv("AUTH_TOKEN_SECRET", SECRET)
    monkeypatch.setattr(auth, "PATH", str(tmp_path / "users.json"))
    (tmp_path / "users.json").write_text(json.dumps({"users": {
        "teacher-a": {"role": "teacher"}, "teacher-b": {"role": "teacher"}, "new-teacher": {"role": "teacher"},
        "S001": {"role": "student", "teacher_id": "teacher-a", "class_id": "a", "approval_status": "approved"},
        "S002": {"role": "student", "teacher_id": "teacher-b", "class_id": "b", "approval_status": "approved"}},
        "classes": {"a": {"id": "a", "teacher_id": "teacher-a"}, "b": {"id": "b", "teacher_id": "teacher-b"}}}), encoding="utf-8")
    processor = DataProcessor(2)
    processor.add_record("1", "Q001", [1], 1)
    processor.add_record("1", "=1+1", [1, 2], 0)
    processor.add_record("2", "Q001", [1], 0)
    app = FastAPI()
    app.include_router(integration.router)
    app.include_router(exam.router)
    app.include_router(grading.router)
    app.state.data_processor = processor
    app.state._train_lock = threading.Lock()
    app.state.kg = SimpleNamespace(get_all_kp_ids=lambda: [1, 2])
    app.state.model = None
    app.state.model_ready = False
    app.state.device = "cpu"
    app.state.grade_store = GradeStore(str(tmp_path))
    app.state.hw_manager = SimpleNamespace()
    app.state.exam_sessions = ExamSessionStore(str(tmp_path))
    app.state.session_a = app.state.exam_sessions.create("甲班", owner_id="teacher-a")["id"]
    app.state.session_b = app.state.exam_sessions.create("乙班", owner_id="teacher-b")["id"]
    report = {"programming": [{"question_id": "P1", "overall": .1, "sandbox": {"enabled": True, "failure_types": ["compile_error"]}}]}
    app.state.grade_store.save_exam("1", report, app.state.session_a)
    app.state.grade_store.save_exam("2", report, app.state.session_b)
    return TestClient(app)


@pytest.mark.parametrize("path", ["status", "template", "scores/export?include_mastery=false", "records/export"])
def test_integration_requires_teacher(client, path):
    assert client.get("/api/integration/" + path).status_code == 401
    assert client.get("/api/integration/" + path, headers=_headers("S001", "student")).status_code == 403


def test_integration_status_counts_only_visible_students(client):
    response = client.get("/api/integration/status", headers=_headers())
    assert response.status_code == 200
    data = response.json()
    assert data["data"]["students"] == 1 and data["data"]["records"] == 2
    assert data["import"]["columns"] == ["学号", "题号", "知识点", "对错"]
    assert "current_record_count" not in data["model"]


def test_records_export_has_bom_scope_and_formula_sanitization(client):
    response = client.get("/api/integration/records/export", headers=_headers())
    assert response.status_code == 200
    assert response.content.startswith(b"\xef\xbb\xbf")
    rows = _rows(response)
    assert rows[0] == ["学号", "题号", "知识点", "对错"]
    assert len(rows) == 3 and {row[0] for row in rows[1:]} == {"1"}
    assert rows[2][1] == "'=1+1"
    assert "attachment" in response.headers["content-disposition"]
    assert response.headers["cache-control"] == "no-store"


def test_single_student_export_accepts_account_alias_and_rejects_other_class(client):
    assert len(_rows(client.get("/api/integration/records/export?student_id=S001", headers=_headers()))) == 3
    assert client.get("/api/integration/records/export?student_id=S002", headers=_headers()).status_code == 403


def test_fast_score_export_uses_statistics_without_model(client):
    response = client.get("/api/integration/scores/export?include_mastery=false", headers=_headers())
    assert response.status_code == 200
    rows = _rows(response)
    assert rows[0] == ["学号", "内部编号", "答题总数", "答对数", "正确率(%)"]
    assert rows[1] == ["1", "1", "2", "1", "50.0"]
    assert len(rows) == 2
    assert client.get("/api/integration/scores/export", headers=_headers()).status_code == 503


def test_mastery_export_uses_model_mapping_and_source_labels(client):
    client.app.state.model_ready = True
    client.app.state.model_metadata = {"version": "test-v1", "trained_at": "2026-10-08T12:00:00", "ready": True}
    calls = []
    def mastery(sid, kp_ids, device):
        calls.append((sid, kp_ids, device))
        return [.2, .9]
    client.app.state.model = SimpleNamespace(get_student_mastery=mastery)
    response = client.get("/api/integration/scores/export", headers=_headers())
    assert response.status_code == 200 and calls == [(1, [1, 2], "cpu")]
    rows = _rows(response)
    assert rows[0][5].startswith("模型估计") and rows[1][5:] == ["55.0", "1", "test-v1", "2026-10-08T12:00:00"]


def test_teacher_without_class_receives_empty_export(client):
    response = client.get("/api/integration/records/export", headers=_headers("new-teacher"))
    assert response.status_code == 200 and len(_rows(response)) == 1


def test_csv_neutralizes_whitespace_prefixed_formula_cells():
    response = integration._csv_download("测试\r\n.csv", ["x"], [[" @SUM(1,2)"], ["\t=1+1"], ["-1+2"], [3]])
    rows = list(csv.reader(io.StringIO(response.body.decode("utf-8-sig"))))
    assert rows[1:4] == [["' @SUM(1,2)"], ["'\t=1+1"], ["'-1+2"]]
    assert "\r" not in response.headers["content-disposition"] and "\n" not in response.headers["content-disposition"]


def test_grade_rejects_other_teacher_session_before_grader_access(client):
    session = client.app.state.session_b
    response = client.post("/api/grade/exam", headers=_headers(), json={"student_id": "1", "session_id": session, "answers": {"Q001": "A"}})
    assert response.status_code == 403
    response = client.post("/api/grade/batch", headers=_headers(), data={"session_id": session}, files={"file": ("answers.csv", "student_id,Q001\n1,A", "text/csv")})
    assert response.status_code == 403


def test_code_failure_statistics_accept_session_and_enforce_owner(client):
    response = client.get("/api/grade/class-code-failures", headers=_headers())
    assert response.status_code == 200 and response.json()["evaluated_programs"] == 1
    assert client.get("/api/grade/class-code-failures?session_id=" + client.app.state.session_a, headers=_headers()).json()["failure_types"] == {"compile_error": 1}
    assert client.get("/api/grade/class-code-failures?session_id=" + client.app.state.session_b, headers=_headers()).status_code == 403
    assert client.get("/api/grade/class-code-failures?session_id=missing", headers=_headers()).status_code == 404


def test_mastery_export_finishes_one_version_before_model_swap(client):
    state = client.app.state
    state.model_ready = True
    state.model_metadata = {"version": "old", "ready": True}
    entered, finish_inference, attempted_swap, swapped = (threading.Event() for _ in range(4))
    def old_mastery(sid, kp_ids, device):
        assert sid == 1
        entered.set()
        assert finish_inference.wait(5)
        return [.2, .8]
    state.model = SimpleNamespace(get_student_mastery=old_mastery)
    new_processor = DataProcessor(2)
    new_processor.add_record("2", "Q001", [1], 0)
    new_processor.add_record("1", "Q001", [1], 1)
    def swap():
        attempted_swap.set()
        with state._train_lock:
            state.data_processor = new_processor
            state.model = SimpleNamespace(get_student_mastery=lambda sid, kps, device: [.8, .8] if sid == 2 else [.1, .1])
            state.model_metadata = {"version": "new", "ready": True}
            swapped.set()
    with ThreadPoolExecutor(max_workers=2) as pool:
        export = pool.submit(client.get, "/api/integration/scores/export", headers=_headers())
        assert entered.wait(5)
        activation = pool.submit(swap)
        assert attempted_swap.wait(5) and not swapped.is_set()
        finish_inference.set()
        first = export.result(timeout=5)
        activation.result(timeout=5)
    assert first.status_code == 200
    assert _rows(first)[1][1] == "1" and _rows(first)[1][7] == "old"
    second = client.get("/api/integration/scores/export", headers=_headers())
    assert second.status_code == 200
    assert _rows(second)[1][1] == "2" and _rows(second)[1][5] == "80.0" and _rows(second)[1][7] == "new"


def test_auto_paper_uses_internal_mapping_and_requires_ready_model(client, monkeypatch):
    state = client.app.state
    processor = DataProcessor(1)
    processor.add_record("100", "Q001", [1], 1)
    state.data_processor = processor
    state.kg = SimpleNamespace(get_all_kp_ids=lambda: [1], nodes={1: SimpleNamespace(name="知识点1", chapter="章节1")})
    calls = []
    state.model = SimpleNamespace(student_embedding=SimpleNamespace(num_embeddings=2),
        get_student_mastery=lambda sid, kps, device: calls.append(sid) or [.2])
    monkeypatch.setattr(auth, "student_is_approved", lambda sid: sid == "S100")
    monkeypatch.setattr("utils.auto_paper.generate_paper", lambda **kwargs: {"student_id": kwargs["student_id"], "question_ids": []})
    request_headers = _headers("S100", "student")
    response = client.post("/api/auto-paper", headers=request_headers, json={"student_id": "S100"})
    assert response.status_code == 503 and calls == []
    state.model_ready = True
    response = client.post("/api/auto-paper", headers=request_headers, json={"student_id": "S100"})
    assert response.status_code == 200 and calls == [1]
    assert response.json()["student_id"] == 100
