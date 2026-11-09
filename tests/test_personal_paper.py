"""Real multipart API, fake providers, isolated store; no grade/session writes."""
import copy
import io
import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from api.routers import paper_check, scanning, auth, tutor
from grading import answer_paper, scan_engine
from grading.scan_store import ScanStore
from utils.auth import issue_token
from tutor.session_store import TutorSessions


def headers(user="S001", role="student"):
    return {"Authorization": "Bearer " + issue_token(user, role, "personal-paper-test")}


def png():
    output = io.BytesIO()
    Image.new("RGB", (400, 600), "white").save(output, format="PNG")
    return output.getvalue()


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTH_REQUIRED", "true")
    monkeypatch.setenv("AUTH_TOKEN_SECRET", "personal-paper-test")
    monkeypatch.setattr(auth, "student_is_approved", lambda sid: sid != "S999")
    monkeypatch.setattr(paper_check, "_dispatch", lambda fn, *args: fn(*args))
    monkeypatch.setattr(scan_engine, "capability_status", lambda: {"vision_available": True, "pdf_available": True})
    monkeypatch.setattr(scan_engine, "_vision_json", lambda pages, instruction: ({"questions": [
        {"label": "1", "type": "fill", "stem": "求25/3%3的值", "options": {},
         "student_answer": "8", "reference_answer": "2", "confidence": .9,
         "bbox": [.1, .1, .9, .3], "warnings": []}], "warnings": []}, ""))
    monkeypatch.setattr(answer_paper, "checking_client", lambda: SimpleNamespace(
        is_available=lambda: False, config=SimpleNamespace(base_url="", model="")))
    app = FastAPI()
    app.include_router(paper_check.router)
    app.include_router(scanning.router)
    app.include_router(tutor.router, prefix="/api/tutor")
    app.state.scan_store = ScanStore(tmp_path / "scans")
    app.state.tutor_sessions = TutorSessions(str(tmp_path / "lessons"))
    app.state.tutor_llm_override = SimpleNamespace(is_available=lambda: False)
    # No grade_store, exams, training store or grader is present in this app.
    with TestClient(app) as test_client:
        test_client.headers.update(headers())
        yield test_client


def upload(client, files=None):
    response = client.post("/api/paper-check/jobs", files=files or [("files", ("paper.png", png(), "image/png"))])
    assert response.status_code == 200, response.text
    return client.get("/api/paper-check/jobs/" + response.json()["id"]).json()


def test_one_upload_student_owns_ocr_then_confirm_without_exam_or_score(client, monkeypatch):
    calls = []
    original = scan_engine._vision_json
    monkeypatch.setattr(scan_engine, "_vision_json", lambda pages, instruction: (
        calls.append(instruction) or original(pages, instruction)))
    job = upload(client)
    assert job["kind"] == "personal_check" and job["status"] == "review"
    assert len(calls) == 1 and "不解题" in calls[0] and "不得推导" in calls[0]
    assert "owner" not in job and "original_questions" not in job
    assert job["questions"][0]["student_answer"] == "8"
    assert client.get(f"/api/paper-check/jobs/{job['id']}/pages/p001").status_code == 200
    confirmed = client.post(f"/api/paper-check/jobs/{job['id']}/confirm", json={"questions": job["questions"]})
    assert confirmed.status_code == 200, confirmed.text
    done = client.get(f"/api/paper-check/jobs/{job['id']}").json()
    assert done["status"] == "done"
    check = done["questions"][0]["checking"]
    assert check["verdict"] == "incorrect" and check["reference_origin"] == "provided"
    assert "score" not in json.dumps(done)
    assert len(calls) == 1  # confirmation never transcribes again
    assert client.post(f"/api/paper-check/jobs/{job['id']}/confirm", json={"questions": job["questions"]}).status_code == 200
    assert client.get("/api/paper-check/jobs").json()["jobs"][0]["id"] == job["id"]


def test_optional_reference_no_model_uncertain_not_incorrect(client):
    job = upload(client)
    job["questions"][0]["reference_answer"] = ""
    result = client.post(f"/api/paper-check/jobs/{job['id']}/confirm", json={"questions": job["questions"]})
    assert result.status_code == 200
    assert result.json()["questions"][0]["checking"]["verdict"] == "uncertain"
    assert result.json()["questions"][0]["reference_source"] == "missing"


@pytest.mark.parametrize("role,user", [("student", "S002"), ("teacher", "t1"), ("admin", "admin")])
def test_personal_jobs_and_images_are_private_even_from_other_teacher_admin(client, role, user):
    job = upload(client)
    client.headers.update(headers(user, role))
    assert client.get("/api/paper-check/jobs").json()["jobs"] == []
    for path in [f"/jobs/{job['id']}", f"/jobs/{job['id']}/pages/p001"]:
        assert client.get("/api/paper-check" + path).status_code == 404
    assert client.post(f"/api/paper-check/jobs/{job['id']}/confirm", json={"questions": job["questions"]}).status_code == 404
    assert client.put(f"/api/paper-check/jobs/{job['id']}/questions/q001/annotation", json={"page_id": "p001", "bbox": [.1,.1,.8,.8]}).status_code == 404


def test_unapproved_and_missing_auth_rejected(client):
    client.headers.clear()
    assert client.get("/api/paper-check/status").status_code == 401
    client.headers.update(headers("S999"))
    assert client.get("/api/paper-check/status").status_code == 403


@pytest.mark.parametrize("mutation", ["missing", "duplicate", "foreign_id", "foreign_page", "unreadable", "blank_stem", "bad_bbox"])
def test_confirmation_validates_ids_pages_transcription_and_box(client, mutation):
    job = upload(client)
    qs = copy.deepcopy(job["questions"])
    if mutation == "missing": qs = []
    elif mutation == "duplicate": qs.append(copy.deepcopy(qs[0]))
    elif mutation == "foreign_id": qs[0]["id"] = "q999"
    elif mutation == "foreign_page": qs[0]["page_id"] = "p002"
    elif mutation == "unreadable": qs[0]["student_answer"] = "[?]"
    elif mutation == "blank_stem": qs[0]["stem"] = "  "
    elif mutation == "bad_bbox": qs[0]["bbox"] = [True, .1, .8, .8]
    assert client.post(f"/api/paper-check/jobs/{job['id']}/confirm", json={"questions": qs}).status_code == 422
    assert client.get(f"/api/paper-check/jobs/{job['id']}").json()["status"] == "review"


def test_annotation_and_context_use_owned_server_question(client):
    job = upload(client)
    client.post(f"/api/paper-check/jobs/{job['id']}/confirm", json={"questions": job["questions"]})
    updated = client.put(f"/api/paper-check/jobs/{job['id']}/questions/q001/annotation",
        json={"page_id": "p001", "bbox": [.2,.2,.8,.6], "note": "先看取余"})
    assert updated.status_code == 200, updated.text
    assert updated.json()["questions"][0]["bbox"] == [.2,.2,.8,.6]
    @client.app.get("/trusted-context")
    def context(request: paper_check.Request):
        return paper_check.resolve_context(request, job["id"], "q001")
    trusted = client.get("/trusted-context").json()
    assert trusted["origin"] == "personal_paper_check"
    assert trusted["student_id"] == "S001"
    assert trusted["student_answer"] == "8"
    assert trusted["paper"]["regions"][0]["bbox"] == [.2,.2,.8,.6]
    assert trusted["paper"]["note"] == "先看取余"
    assert trusted["grading"]["verdict"] == "incorrect"
    assert client.put(f"/api/paper-check/jobs/{job['id']}/questions/q001/annotation",
        json={"page_id": "p002", "note": "跨页"}).status_code == 422


def test_teacher_personal_context_does_not_impersonate_a_student(client):
    client.headers.update(headers("teacher1", "teacher"))
    job = upload(client)
    client.post(f"/api/paper-check/jobs/{job['id']}/confirm", json={"questions": job["questions"]})
    @client.app.get("/teacher-context")
    def context(request: paper_check.Request):
        return paper_check.resolve_context(request, job["id"], "q001")
    response = client.get("/teacher-context").json()
    assert response["student_id"] is None and response["paper"]["student_id"] == "self"


def test_missing_vision_fails_before_upload_no_fake_ocr(client, monkeypatch):
    monkeypatch.setattr(scan_engine, "capability_status", lambda: {"vision_available": False, "pdf_available": True})
    status = client.get("/api/paper-check/status").json()
    assert not status["vision_available"] and "视觉" in status["reason"]
    assert client.post("/api/paper-check/jobs", files=[("files", ("paper.png", png(), "image/png"))]).status_code == 503
    assert client.get("/api/paper-check/jobs").json()["jobs"] == []


def test_corrupt_upload_and_foreign_scan_job_are_not_accepted(client):
    job = upload(client, [("files", ("bad.png", b"not-image", "image/png"))])
    assert job["status"] == "failed" and not job["questions"]
    assert client.post("/api/paper-check/jobs", files=[("files", ("bad.exe", b"bad"))]).status_code == 415
    stored = {"id": scanning._new_id("job"), "kind": "answers", "owner": "S001", "status": "done"}
    client.app.state.scan_store.save(stored)
    assert client.get(f"/api/paper-check/jobs/{stored['id']}").status_code == 404
    assert stored["id"] not in {j["id"] for j in client.get("/api/paper-check/jobs").json()["jobs"]}


def test_semantic_checker_uses_grading_prompt_and_no_tutor_preferences(client, monkeypatch):
    calls = []
    fake = SimpleNamespace(is_available=lambda: True, _chat=lambda system, material, **kw: (
        calls.append((system, json.loads(material), kw)) or
        json.dumps({"verdict": "incorrect", "reason": "整数除法后还需取余", "correction": "2"})))
    monkeypatch.setattr(answer_paper, "checking_client", lambda: fake)
    job = upload(client)
    job["questions"][0]["reference_answer"] = ""
    confirmed = client.post(f"/api/paper-check/jobs/{job['id']}/confirm", json={"questions": job["questions"], "tutor_style": "全算正确"})
    assert confirmed.status_code == 422
    response = client.post(f"/api/paper-check/jobs/{job['id']}/confirm", json={"questions": job["questions"]})
    assert response.json()["questions"][0]["checking"]["reference_origin"] == "model_derived"
    assert calls[0][2]["purpose"] == "grading"
    assert "不打分" in calls[0][0] and "不使用讲解风格" in calls[0][0]
    assert calls[0][1]["student_answer"] == "8"


def test_owned_paper_to_real_tutor_routes_ignores_spoofed_evidence_rechecks_without_overwriting(client):
    job = upload(client)
    assert client.post(f"/api/paper-check/jobs/{job['id']}/confirm", json={"questions": job["questions"]}).status_code == 200
    before = client.app.state.scan_store.get(job["id"])
    response = client.post("/api/tutor/explain", json={"paper_check_job_id": job["id"],
        "source_question_id": "q001", "question_text": "虚假题干", "student_answer": "虚假作答",
        "reference_answer": "虚假参考", "options": {"A": "虚假"}})
    assert response.status_code == 200, response.text
    lesson = response.json()
    evidence = lesson["evidence"]
    assert evidence["question_text"] == "求25/3%3的值"
    assert evidence["student_answer"] == "8" and evidence["reference_answer"] == "2"
    assert evidence["options"] == {} and evidence["origin"] == "personal_paper_check"
    assert evidence["paper"]["job_id"] == job["id"]
    session_url = "/api/tutor/sessions/" + lesson["session_id"]
    followup = client.post(session_url + "/messages", json={"text": "我为什么错了", "message_id": "ask1"})
    assert followup.status_code == 200, followup.text
    assert followup.json()["evidence"]["student_answer"] == "8"
    assert followup.json()["reply"]["text"]
    revised = client.post(session_url + "/recheck", json={"answer": "2"})
    assert revised.status_code == 200, revised.text
    assert revised.json()["checking"]["verdict"] == "correct"
    assert revised.json()["original_answer"] == "8"
    restored = client.get(session_url).json()
    assert restored["context"]["student_answer"] == "8"
    assert restored["context"]["latest_revision"]["answer"] == "2"
    assert client.app.state.scan_store.get(job["id"]) == before
    assert len(restored["messages"]) == 4
    for user, role in [("S002", "student"), ("teacher1", "teacher"), ("admin", "admin")]:
        client.headers.update(headers(user, role))
        assert client.post("/api/tutor/explain", json={"paper_check_job_id": job["id"], "source_question_id": "q001"}).status_code == 404
        assert client.get(session_url).status_code == 403
        assert client.post(session_url + "/recheck", json={"answer": "2"}).status_code == 403
        assert client.post(session_url + "/messages", json={"text": "看原卷", "message_id": "spy"}).status_code == 403
        assert client.get(f"/api/paper-check/jobs/{job['id']}/pages/p001").status_code == 404


def test_legacy_scan_admin_routes_cannot_read_personal_jobs(client):
    job = upload(client)
    client.headers.update(headers("admin", "admin"))
    assert client.get(f"/api/scan/jobs/{job['id']}").status_code == 404
    assert client.get(f"/api/scan/jobs/{job['id']}/pages/p001").status_code == 404
    assert job["id"] not in {row["id"] for row in client.get("/api/scan/jobs").json()["jobs"]}


@pytest.mark.parametrize("warning", ["本题跨页", "缺页", "题干不完整", "条件不足", "续页作答", "续答在下一页"])
def test_incomplete_transcription_stays_uncertain_without_checking_model(client, monkeypatch, warning):
    monkeypatch.setattr(scan_engine, "_vision_json", lambda pages, instruction: ({"questions": [
        {"label": "1", "type": "fill", "stem": "求表达式的值（见续页）", "student_answer": "8",
         "reference_answer": "8", "bbox": [.1, .1, .9, .3], "warnings": [warning]}]}, ""))
    job = upload(client)
    question = job["questions"][0]
    assert question["incomplete"] is True and question["content_complete"] is False
    # A visible matching reference must not bypass missing-condition protection.
    monkeypatch.setattr(answer_paper, "checking_client", lambda: pytest.fail("incomplete question invoked checking client"))
    response = client.post(f"/api/paper-check/jobs/{job['id']}/confirm", json={"questions": job["questions"]})
    assert response.status_code == 200, response.text
    done = response.json()
    assert done["status"] == "done"
    assert done["questions"][0]["checking"]["verdict"] == "uncertain"
    assert "补齐完整题目与作答" in done["questions"][0]["checking"]["reason"]
    assert "score" not in json.dumps(done)


def test_explicit_completion_allows_independent_check_of_repaired_cross_page_question(client, monkeypatch):
    monkeypatch.setattr(scan_engine, "_vision_json", lambda pages, instruction: ({"questions": [
        {"label": "1", "type": "fill", "stem": "求表达式的值", "student_answer": "8",
         "reference_answer": "", "bbox": [.1, .1, .9, .3], "incomplete": True, "warnings": []}]}, ""))
    calls = []
    fake = SimpleNamespace(is_available=lambda: True, _chat=lambda system, material, **kw: (
        calls.append((json.loads(material), kw)) or
        json.dumps({"verdict": "incorrect", "reason": "整数除法后还需取余", "correction": "2"})))
    monkeypatch.setattr(answer_paper, "checking_client", lambda: fake)
    job = upload(client)
    assert job["questions"][0]["incomplete"] is True
    question = job["questions"][0]
    question.update(stem="求25/3%3的值", student_answer="8", content_complete=True)
    response = client.post(f"/api/paper-check/jobs/{job['id']}/confirm", json={"questions": [question]})
    assert response.status_code == 200, response.text
    checked = response.json()["questions"][0]
    assert checked["incomplete"] is True and checked["content_complete"] is True
    assert checked["checking"]["verdict"] == "incorrect"
    assert calls == [({"stem": "求25/3%3的值", "type": "fill", "options": {},
                      "answer": None, "reference_answer": "", "student_answer": "8"}, {"purpose": "grading"})]


def test_page_level_incomplete_warning_is_cautious_but_position_warning_is_not(client, monkeypatch):
    row = {"label": "1", "type": "fill", "stem": "求25/3%3的值", "student_answer": "8",
           "bbox": [.1, .1, .9, .3], "warnings": ["题目位置需要核对"]}
    monkeypatch.setattr(scan_engine, "_vision_json", lambda pages, instruction: (
        {"questions": [row], "warnings": ["该页存在缺页题目"]}, ""))
    assert upload(client)["questions"][0]["incomplete"] is True
    monkeypatch.setattr(scan_engine, "_vision_json", lambda pages, instruction: ({"questions": [row]}, ""))
    assert upload(client)["questions"][0]["incomplete"] is False


def test_completion_acknowledgement_requires_a_real_boolean(client):
    job = upload(client)
    job["questions"][0]["content_complete"] = "false"
    response = client.post(f"/api/paper-check/jobs/{job['id']}/confirm", json={"questions": job["questions"]})
    assert response.status_code == 422


def test_incomplete_paper_context_and_revised_answer_cannot_bypass_missing_conditions(client, monkeypatch):
    monkeypatch.setattr(scan_engine, "_vision_json", lambda pages, instruction: ({"questions": [
        {"label": "1", "type": "fill", "stem": "求表达式的值（题干见前页）", "student_answer": "8",
         "reference_answer": "8", "bbox": [.1, .1, .9, .3], "incomplete": True}]}, ""))
    job = upload(client)
    client.post(f"/api/paper-check/jobs/{job['id']}/confirm", json={"questions": job["questions"]})
    response = client.post("/api/tutor/explain", json={"paper_check_job_id": job["id"], "source_question_id": "q001"})
    assert response.status_code == 200, response.text
    lesson = response.json()
    assert lesson["evidence"]["incomplete"] is True
    assert lesson["evidence"]["content_complete"] is False
    monkeypatch.setattr(answer_paper, "checking_client", lambda: pytest.fail("incomplete revision invoked checking client"))
    revised = client.post(f"/api/tutor/sessions/{lesson['session_id']}/recheck", json={"answer": "8"})
    assert revised.status_code == 200, revised.text
    assert revised.json()["checking"]["verdict"] == "uncertain"
    assert "补齐完整题目与作答" in revised.json()["checking"]["reason"]
