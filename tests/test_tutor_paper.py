"""Original exam provenance in lessons and authenticated per-student page reads."""
import io

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from api.routers import auth, tutor
from grading.scan_store import ScanStore
from tutor.session_store import TutorSessions
from utils.auth import issue_token
from utils.grade_store import GradeStore


JOB = "job_" + "c" * 24
SESSION = "paper_exam"


def headers(user="teacher1", role="teacher"):
    return {"Authorization": "Bearer " + issue_token(user, role, "paper-test-secret")}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTH_REQUIRED", "true")
    monkeypatch.setenv("AUTH_TOKEN_SECRET", "paper-test-secret")
    monkeypatch.setattr(auth, "student_is_approved", lambda sid: True)
    monkeypatch.setattr(auth, "teacher_can_access_student", lambda teacher, sid: True)
    app = FastAPI()
    app.include_router(tutor.router, prefix="/api/tutor")
    app.state.scan_store = ScanStore(tmp_path / "scans")
    app.state.grade_store = GradeStore(str(tmp_path / "grades"))
    app.state.tutor_sessions = TutorSessions(str(tmp_path / "lessons"))
    class Offline:
        def is_available(self):
            return False
    app.state.tutor_llm_override = Offline()
    question = {"id": "Q1", "label": "三（2）", "type": "single_choice", "score": 5,
                "stem": "int 表示什么类型？", "options": {"A": "整数", "B": "字符串"},
                "answer": "A", "reference_answer": "", "kp_id": 7}
    sheets = []
    for index, sid in enumerate(("S001", "S002"), 1):
        pid = f"p{index:03d}"
        sheets.append({"id": pid, "student_id": sid, "page_ids": [pid], "items": [
            {"question_id": "Q1", "answer": "B", "page_id": pid, "bbox": [.1, .2, .8, .4]}]})
        report = {"question_snapshots": {"Q1": question}, "submitted_answers": {"Q1": "B"},
                  "objective": {"results": [{"question_id": "Q1", "given": "B", "score": 0,
                                              "max_score": 5, "correct": 0, "detail": "int 用于整数"}]},
                  "programming": [], "short_answer": [], "needs_review": [],
                  "scan_source": {"job_id": JOB, "sheet_ids": [pid], "confirmed_by": "teacher1"}}
        app.state.grade_store.save_exam(sid, report, SESSION)
        out = io.BytesIO()
        Image.new("RGB", (800, 1000), "white").save(out, "PNG")
        path = app.state.scan_store.page_path(JOB, pid)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(out.getvalue())
    app.state.scan_store.save({"id": JOB, "owner": "teacher1", "kind": "answers", "status": "done",
        "exam": {"id": "exam_" + "a" * 24, "name": "C 语言原卷", "questions": [question]},
        "session_id": SESSION, "result": {"session_id": SESSION}, "sheets": sheets,
        "annotations": [{"sheet_id": "p001", "question_id": "Q1", "page_id": "p001",
                         "bbox": [.15, .25, .9, .5], "note": "对照原卷，区分整数与字符。"}],
        "pages": [{"id": f"p{i:03d}", "width": 800, "height": 1000} for i in (1, 2)]})
    with TestClient(app) as connection:
        connection.headers.update(headers())
        yield connection


def payload(**changes):
    return {"source_question_id": "Q1", "student_id": "1", "exam_session_id": SESSION, **changes}


def page_url(page="p001", **changes):
    params = {"student_id": "1", "exam_session_id": SESSION, "question_id": "Q1", **changes}
    from urllib.parse import urlencode
    return f"/api/tutor/paper/{JOB}/pages/{page}?" + urlencode(params)


def test_detail_and_lesson_preserve_original_paper_note_and_corrected_position(client):
    before = client.app.state.grade_store.get_exam("S001", SESSION)
    result = client.post("/api/tutor/question/detail", json=payload()).json()
    paper = result["evidence"]["paper"]
    assert paper["job_id"] == JOB and paper["exam_name"] == "C 语言原卷"
    assert [page["id"] for page in paper["pages"]] == ["p001"]
    assert paper["regions"][0]["bbox"] == [.15, .25, .9, .5]
    assert "区分整数" in paper["regions"][0]["note"]
    lesson = client.post("/api/tutor/explain", json=payload(student_answer="A"))
    assert lesson.status_code == 200, lesson.text
    data = lesson.json()
    assert data["evidence"]["student_answer"] == "B"
    assert data["evidence"]["reference_answer"] == "A"
    assert sum(s.get("board_title") == "对照原卷" for s in data["script"]["steps"]) == 1
    assert sum(s.get("board_title") == "卷面批注" for s in data["script"]["steps"]) == 1
    restored = client.get("/api/tutor/sessions/" + data["session_id"]).json()
    assert restored["context"]["paper"] == data["evidence"]["paper"]
    assert client.app.state.grade_store.get_exam("S001", SESSION) == before


def test_original_page_access_is_student_exam_question_and_owner_scoped(client):
    response = client.get(page_url())
    assert response.status_code == 200
    assert response.content.startswith(b"\x89PNG")
    assert response.headers["cache-control"] == "no-store"
    assert client.get(page_url("p002")).status_code == 404
    assert client.get(page_url(question_id="unknown")).status_code == 404
    assert client.get(page_url(exam_session_id="another_exam")).status_code == 404
    client.headers.update(headers("teacher2"))
    assert client.get(page_url()).status_code == 403
    client.headers.update(headers("S001", "student"))
    assert client.get(page_url()).status_code == 200
    assert client.get(page_url("p002")).status_code == 404
    assert client.get(page_url("p002", student_id="S002")).status_code == 403


def test_deleted_original_does_not_break_text_lesson(client):
    client.app.state.scan_store.page_path(JOB, "p001").unlink()
    assert client.get(page_url()).status_code == 404
    assert client.post("/api/tutor/question/detail", json=payload()).status_code == 200
    job = client.app.state.scan_store.get(JOB)
    client.app.state.scan_store.path(JOB).unlink()
    data = client.post("/api/tutor/question/detail", json=payload()).json()
    assert "paper" not in data["evidence"]
    assert data["evidence"]["student_answer"] == "B"
    assert job["annotations"]


def test_paper_prompt_treats_annotations_as_material_not_new_visual_facts(client):
    from tutor.dialogue import followup_prompt
    data = client.post("/api/tutor/question/detail", json=payload()).json()
    system, user = followup_prompt(data["evidence"], [], "请结合卷面解释")
    assert "原卷" in system and "未收到图像" in system
    assert "区分整数" in user and "三（2）" in user


def test_report_review_list_remains_pending_in_paper_lesson(client):
    entry = client.app.state.grade_store.data["exams"]["S001"][-1]
    entry["needs_review"] = [{"question_id": "Q1", "reason": "检查标准答案"}]
    result = client.post("/api/tutor/question/detail", json=payload()).json()
    assert result["evidence"]["grading"]["needs_review"] is True
    assert any("等待人工复核" in s["script"] for s in result["steps"])


@pytest.mark.parametrize("change", [{"question_id": "x" * 129}, {"exam_session_id": "x" * 101},
                                    {"student_id": "x" * 81}, {"question_id": ""}])
def test_original_page_query_limits_return_validation_error(client, change):
    assert client.get(page_url(**change)).status_code == 422


def test_supported_student_id_alias_resolves_the_same_scan_report(client):
    store = client.app.state.grade_store
    entries = store.data["exams"].pop("S001")
    entries[-1]["student_id"] = "stu-001"
    store.data["exams"]["stu-001"] = entries
    job = client.app.state.scan_store.get(JOB)
    job["sheets"][0]["student_id"] = "stu-001"
    client.app.state.scan_store.save(job)
    client.headers.update(headers("S001", "student"))
    response = client.post("/api/tutor/question/detail", json=payload())
    assert response.status_code == 200, response.text
    assert response.json()["evidence"]["paper"]["student_id"] == "stu-001"
    assert client.get(page_url()).status_code == 200
    assert client.get("/api/tutor/questions?student_id=1").json()["questions"][0]["question_id"] == "Q1"


def test_multi_page_annotations_are_narrated_once_each():
    from tutor.dialogue import paper_steps
    result = paper_steps([{"type": "summary", "script": "对照本题结果。"}], {
        "source_question_id": "Q1", "paper": {"label": "1", "exam_name": "C 语言原卷",
        "regions": [{"page_id": "p001", "note": "第一页提示"},
                    {"page_id": "p002", "note": "第二页提示"}], "note": "第一页提示\n第二页提示"}})
    text = "\n".join(step["script"] for step in result)
    assert text.count("第一页提示") == 1 and text.count("第二页提示") == 1


def test_recheck_uses_original_question_preserves_original_paper_and_grades(client):
    import copy
    before = copy.deepcopy(client.app.state.grade_store.get_exam("S001", SESSION))
    lesson = client.post("/api/tutor/explain", json=payload()).json()
    route = "/api/tutor/sessions/" + lesson["session_id"] + "/recheck"
    response = client.post(route, json={"answer": "A"})
    assert response.status_code == 200, response.text
    assert response.json()["checking"]["verdict"] == "correct"
    assert response.json()["original_answer"] == "B"
    assert client.app.state.grade_store.get_exam("S001", SESSION) == before
    saved = client.get("/api/tutor/sessions/" + lesson["session_id"]).json()
    assert saved["context"]["student_answer"] == "B"
    assert saved["context"]["latest_revision"]["answer"] == "A"
    client.headers.update(headers("teacher2"))
    assert client.post(route, json={"answer": "A"}).status_code == 403
