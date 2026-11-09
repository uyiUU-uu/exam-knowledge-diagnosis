"""Exercise the actual upload/confirm API with isolated storage and no paid OCR calls."""
import io
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from api.routers import scanning, exam
from grading.grader import Grader
from grading.scan_store import ScanStore
from utils.auth import issue_token
from utils.exam_sessions import ExamSessionStore
from utils.grade_store import GradeStore


QUESTION = {"id": "PAPER1", "type": "single_choice", "stem": "int 的作用是什么？",
            "options": {"A": "整数", "B": "字符串"}, "answer": "A", "kp_id": 7, "score": 5}


@pytest.fixture
def client(tmp_path, monkeypatch, kg):
    from grading import scan_engine
    from api.routers import auth
    monkeypatch.setenv("AUTH_REQUIRED", "true")
    monkeypatch.setenv("AUTH_TOKEN_SECRET", "scan-test-secret")
    monkeypatch.setattr(auth, "teacher_can_access_student", lambda teacher, sid: True)
    monkeypatch.setattr(scanning, "_dispatch", lambda fn, *args: fn(*args))
    monkeypatch.setattr(scan_engine, "recognize_page", lambda *args: {
        "student_id": "S001", "items": [{"question_id": "PAPER1", "answer": "A", "confidence": .91,
                                            "bbox": [.1, .2, .5, .4]}], "warnings": []})
    app = FastAPI()
    app.include_router(scanning.router)
    app.include_router(exam.router)
    app.state.kg = kg
    app.state.scan_store = ScanStore(tmp_path / "scans")
    app.state.grade_store = GradeStore(str(tmp_path / "grades"))
    app.state.exam_sessions = ExamSessionStore(str(tmp_path))
    app.state.review_queue = SimpleNamespace(enqueue=lambda *a, **kw: 1)
    app.state.grader = Grader(review_backend=app.state.review_queue)
    app.state.grader.llm.is_available = lambda: False
    with TestClient(app) as client:
        client.headers.update(_headers("teacher1"))
        yield client


def _headers(user="teacher1", role="teacher"):
    return {"Authorization": "Bearer " + issue_token(user, role, "scan-test-secret")}


def _png():
    output = io.BytesIO()
    Image.new("RGB", (800, 1000), "white").save(output, format="PNG")
    return output.getvalue()


def _exam(client, question=None):
    res = client.post("/api/scan/exams", json={"name": "纸质试卷测试", "questions": [question or QUESTION]})
    assert res.status_code == 200, res.text
    return res.json()


def _job(client, exam_id, files=None):
    res = client.post("/api/scan/jobs", data={"exam_id": exam_id}, files=files or [("files", ("paper.png", _png(), "image/png"))])
    assert res.status_code == 200, res.text
    return client.get("/api/scan/jobs/" + res.json()["id"]).json()


def _confirm(job, confirmed=True):
    return {"sheets": [{"id": s["id"], "student_id": s["student_id"], "items": [
        {"question_id": i["question_id"], "answer": i["answer"], "confirmed": confirmed} for i in s["items"]]}
        for s in job["sheets"]]}


def test_scan_upload_is_draft_until_confirm_and_retries_idempotent(client):
    definition = _exam(client)
    job = _job(client, definition["id"])
    assert job["status"] == "review"
    assert client.app.state.grade_store.get_exam("S001") is None
    assert client.get(f"/api/scan/jobs/{job['id']}/pages/p001").headers["content-type"] == "image/png"
    refused = client.post(f"/api/scan/jobs/{job['id']}/confirm", json=_confirm(job, False))
    assert refused.status_code == 422
    response = client.post(f"/api/scan/jobs/{job['id']}/confirm", json=_confirm(job))
    assert response.status_code == 200, response.text
    finished = client.get(f"/api/scan/jobs/{job['id']}").json()
    assert finished["status"] == "done", finished
    stored = client.app.state.grade_store.get_exam("S001", finished["result"]["session_id"])
    assert stored["objective"]["results"][0]["score"] == 5
    assert stored["question_snapshots"]["PAPER1"]["kp_id"] == 7
    assert stored["scan_source"]["job_id"] == job["id"]
    assert client.post(f"/api/scan/jobs/{job['id']}/confirm", json=_confirm(job)).status_code == 200
    assert len(client.app.state.grade_store.data["exams"]["S001"]) == 1
    diagnosis = client.get(f"/api/exam-sessions/{finished['result']['session_id']}/diagnosis")
    assert diagnosis.status_code == 200, diagnosis.text
    assert diagnosis.json()["student_count"] == 1


def test_private_exam_jobs_images_and_session_denied_to_other_teacher(client):
    definition = _exam(client)
    job = _job(client, definition["id"])
    client.post(f"/api/scan/jobs/{job['id']}/confirm", json=_confirm(job))
    finished = client.get(f"/api/scan/jobs/{job['id']}").json()
    client.headers.update(_headers("teacher2"))
    for url in [f"/api/scan/jobs/{job['id']}", f"/api/scan/jobs/{job['id']}/pages/p001",
                f"/api/scan/exams/{definition['id']}/template"]:
        assert client.get(url).status_code == 404
    assert client.get("/api/scan/exams").json()["exams"] == []
    assert client.get(f"/api/exam-sessions/{finished['result']['session_id']}/diagnosis").status_code == 403
    client.headers.update(_headers("S001", "student"))
    assert client.get("/api/scan/bank").status_code == 403
    assert client.get("/api/scan/jobs").status_code == 403


@pytest.mark.parametrize("update", [{"kp_id": 9999}, {"answer": "AB"}, {"answer": ""}, {"score": 0}, {"stem": "  "}])
def test_exam_requires_valid_standards_and_knowledge_point(client, update):
    q = {**QUESTION, **update}
    assert client.post("/api/scan/exams", json={"name": "试卷", "questions": [q]}).status_code == 422


def test_missing_answers_stay_visible_with_warning(client, monkeypatch):
    from grading import scan_engine
    monkeypatch.setattr(scan_engine, "recognize_page", lambda *args: {"student_id": "", "items": [], "warnings": ["未配置模型"]})
    job = _job(client, _exam(client)["id"])
    assert job["sheets"][0]["items"][0]["answer"] == ""
    assert job["sheets"][0]["items"][0]["confidence"] == 0
    assert job["sheets"][0]["items"][0]["warnings"]
    assert client.post(f"/api/scan/jobs/{job['id']}/confirm", json=_confirm(job)).status_code == 422


def test_invalid_upload_and_mismatched_template_cannot_be_graded(client, monkeypatch):
    from grading import scan_engine
    eid = _exam(client)["id"]
    res = client.post("/api/scan/jobs", data={"exam_id": eid}, files={"files": ("paper.exe", b"bad")})
    assert res.status_code == 415
    corrupt = _job(client, eid, [("files", ("bad.png", b"not an image", "image/png"))])
    assert corrupt["status"] == "failed"
    monkeypatch.setattr(scan_engine, "recognize_page", lambda *args: {"blocked": True})
    mismatch = _job(client, eid)
    assert mismatch["status"] == "failed"
    assert "不匹配" in mismatch["error"]


def test_multiple_pages_grouped_and_conflicting_transcription_needs_check(client):
    job = _job(client, _exam(client)["id"], [("files", ("p1.png", _png(), "image/png")),
                                            ("files", ("p2.png", _png(), "image/png"))])
    assert len(job["sheets"]) == 1
    item = job["sheets"][0]["items"][0]
    assert item["confidence"] == 0 and "多页" in item["warnings"][-1]
    assert len(job["sheets"][0]["page_ids"]) == 2


def test_restart_marks_inflight_interrupted(tmp_path):
    store = ScanStore(tmp_path)
    jid = "job_" + "a" * 24
    store.save({"id": jid, "status": "recognizing", "owner": "teacher", "pages": []})
    restored = ScanStore(tmp_path).get(jid)
    assert restored["status"] == "failed"
    assert "重启" in restored["error"]


def test_real_http_injects_request_into_exam_session_routes(client):
    assert client.get("/api/exam-sessions").status_code == 200
    parameters = client.get("/openapi.json").json()["paths"]["/api/exam-sessions"]["get"]["parameters"]
    assert not any(p["name"] == "request" for p in parameters)


def test_draft_survives_reload_and_keeps_original_ocr(client):
    job = _job(client, _exam(client)["id"])
    payload = _confirm(job)
    payload["sheets"][0]["items"][0]["answer"] = "B"
    saved = client.put(f"/api/scan/jobs/{job['id']}/draft", json=payload)
    assert saved.status_code == 200, saved.text
    restored = client.get(f"/api/scan/jobs/{job['id']}").json()
    assert restored["sheets"][0]["items"][0]["answer"] == "B"
    assert restored["sheets"][0]["items"][0]["confirmed"]
    raw = client.app.state.scan_store.get(job["id"])
    assert raw["sheets"][0]["items"][0]["answer"] == "A"
    assert client.app.state.grade_store.get_exam("S001") is None


def test_unreadable_marker_and_mismatched_student_block_grade(client):
    eid = _exam(client)["id"]
    job = _job(client, eid)
    payload = _confirm(job)
    payload["sheets"][0]["items"][0]["answer"] = "[?]"
    assert client.post(f"/api/scan/jobs/{job['id']}/confirm", json=payload).status_code == 422
    res = client.post("/api/scan/jobs", data={"exam_id": eid, "student_id": "S002"},
                      files={"files": ("paper.png", _png(), "image/png")})
    result = client.get(f"/api/scan/jobs/{res.json()['id']}").json()
    assert result["status"] == "failed" and "学号" in result["error"]


def test_static_program_scan_is_provisional_without_diagnostic_evidence(client, monkeypatch):
    from grading import scan_engine
    monkeypatch.setenv("CODE_RUNNER_ENABLED", "false")
    q = {**QUESTION, "type": "programming", "reference_answer": "int main(){return 0;}", "score": 20}
    monkeypatch.setattr(scan_engine, "recognize_page", lambda *a: {"student_id": "S001", "items": [
        {"question_id": "PAPER1", "answer": "int main(){return 0;}", "confidence": .9}]})
    job = _job(client, _exam(client, q)["id"])
    response = client.post(f"/api/scan/jobs/{job['id']}/confirm", json=_confirm(job))
    assert response.status_code == 200
    finished = client.get(f"/api/scan/jobs/{job['id']}").json()
    assert finished["status"] == "done", finished
    report = finished["result"]["reports"][0]
    assert report["needs_review"] and report["programming"][0]["pending"]
    assert report["kp_mastery"] == {} and report["answer_records"] == []


def test_real_two_student_pdf_upload_recognition_grading_and_diagnosis(client, monkeypatch):
    import importlib
    from grading import scan_engine
    from PIL import ImageDraw
    # Restore the real local engine, not the deterministic OCR fixture.
    real_scan = importlib.reload(scan_engine)
    for key in ("TUTOR_VISION_API_KEY", "TUTOR_VISION_BASE_URL", "TUTOR_VISION_MODEL"):
        monkeypatch.delenv(key, raising=False)
    definition = _exam(client)
    pages = []
    for sid, answer in [("S001", "A"), ("S002", "B")]:
        template = real_scan.create_template(definition["id"], definition["name"], definition["questions"], sid)
        raster = real_scan.render_upload(template, "paper.pdf")[0]
        image = Image.open(io.BytesIO(raster["png"])).convert("RGB")
        draw = ImageDraw.Draw(image)
        bubble = next(b for b in real_scan._layout(definition["questions"])[0][0]["bubbles"] if b["label"] == answer)
        x, y, r = [bubble[k] * real_scan.SCALE for k in ("x", "y", "r")]
        draw.ellipse((x-r+1, y-r+1, x+r-1, y+r-1), fill="black")
        pages.append(image)
    pdf = io.BytesIO()
    pages[0].save(pdf, format="PDF", save_all=True, append_images=pages[1:], resolution=144)
    job = _job(client, definition["id"], [("files", ("class-scans.pdf", pdf.getvalue(), "application/pdf"))])
    assert job["status"] == "review", job
    assert {s["student_id"]: s["items"][0]["answer"] for s in job["sheets"]} == {"S001": "A", "S002": "B"}
    assert client.post(f"/api/scan/jobs/{job['id']}/confirm", json=_confirm(job)).status_code == 200
    result = client.get(f"/api/scan/jobs/{job['id']}").json()["result"]
    assert {r["student_id"]: r["objective"]["results"][0]["score"] for r in result["reports"]} == {"S001": 5, "S002": 0}
    diagnosis = client.get(f"/api/exam-sessions/{result['session_id']}/diagnosis")
    assert diagnosis.status_code == 200 and diagnosis.json()["student_count"] == 2
