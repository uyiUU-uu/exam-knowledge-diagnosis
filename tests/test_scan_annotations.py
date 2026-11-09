"""Paper notes retain provenance, corrected transcription and student boundaries."""
import copy

import pytest
from pydantic import ValidationError

from grading.paper_annotations import build_paper_context
from grading.scan_store import ScanStore
from tests.test_scanning_api import client, _confirm, _exam, _headers, _job, _png


def _finished(client):
    job = _job(client, _exam(client)["id"])
    result = client.post(f"/api/scan/jobs/{job['id']}/confirm", json=_confirm(job))
    assert result.status_code == 200, result.text
    return client.get(f"/api/scan/jobs/{job['id']}").json()


def _annotation(job, **changes):
    return {"sheet_id": job["sheets"][0]["id"], "question_id": "PAPER1", "page_id": "p001",
            "bbox": [.15, .25, .8, .5], "note": "区分类型与变量。", **changes}


def test_annotations_replace_persist_and_do_not_change_report(client):
    job = _finished(client)
    original_report = copy.deepcopy(job["result"]["reports"])
    url = f"/api/scan/jobs/{job['id']}/annotations"
    annotation = _annotation(job)
    saved = client.put(url, json={"annotations": [annotation]})
    assert saved.status_code == 200, saved.text
    assert saved.json()["annotations"] == [annotation]
    assert client.get(f"/api/scan/jobs/{job['id']}").json()["annotations"] == [annotation]
    assert client.put(url, json={}).status_code == 422
    assert client.get(f"/api/scan/jobs/{job['id']}").json()["annotations"] == [annotation]
    reloaded = ScanStore(client.app.state.scan_store.root).get(job["id"])
    assert reloaded["annotations"] == [annotation]
    assert reloaded["result"]["reports"] == original_report
    assert client.put(url, json={"annotations": []}).json()["annotations"] == []


def test_note_only_region_retains_observed_ocr_location(client):
    job = _finished(client)
    annotation = _annotation(job, bbox=None)
    saved = client.put(f"/api/scan/jobs/{job['id']}/annotations", json={"annotations": [annotation]})
    assert saved.status_code == 200, saved.text
    raw = client.app.state.scan_store.get(job["id"])
    report = client.app.state.grade_store.get_exam("S001", job["result"]["session_id"])
    paper = build_paper_context(raw, report, "PAPER1")
    assert paper["regions"] == [{"page_id": "p001", "bbox": [.1, .2, .5, .4], "note": annotation["note"]}]
    assert paper["student_answer"] == "A" and paper["status"] == "graded"


def test_note_only_on_truly_unlocated_answer_never_invents_a_rectangle(client, monkeypatch):
    from grading import scan_engine
    monkeypatch.setattr(scan_engine, "recognize_page", lambda *args: {"student_id": "S001", "items": []})
    job = _finished(client)
    annotation = _annotation(job, bbox=None)
    assert client.put(f"/api/scan/jobs/{job['id']}/annotations", json={"annotations": [annotation]}).status_code == 200
    report = client.app.state.grade_store.get_exam("S001", job["result"]["session_id"])
    paper = build_paper_context(client.app.state.scan_store.get(job["id"]), report, "PAPER1")
    assert paper["regions"] == [{"page_id": "p001", "bbox": None, "note": annotation["note"]}]


@pytest.mark.parametrize("change", [
    {"bbox": [0, 0, 0, .5]}, {"bbox": [-.1, 0, .5, .5]}, {"bbox": [0, 0, 1.1, 1]},
    {"bbox": [0, 0, True, .5]}, {"bbox": [0, 0, "1", .5]}, {"bbox": [0, 0, .5]},
    {"bbox": None, "note": "   "}, {"note": "x" * 2001}, {"note": 123},
    {"page_id": "p999"}, {"sheet_id": "p999"}, {"question_id": "UNKNOWN"},
    {"page_id": "../p001"}, {"unexpected": "ignored?"},
])
def test_annotation_validation_is_atomic(client, change):
    job = _finished(client)
    response = client.put(f"/api/scan/jobs/{job['id']}/annotations",
                          json={"annotations": [_annotation(job), _annotation(job, **change)]})
    assert response.status_code == 422, response.text
    assert client.app.state.scan_store.get(job["id"]).get("annotations", []) == []


def test_nonfinite_bbox_is_rejected_before_persistence():
    from api.routers.scanning import PaperAnnotation
    for invalid in (float("nan"), float("inf"), -float("inf")):
        with pytest.raises(ValidationError):
            PaperAnnotation(sheet_id="p001", question_id="Q1", page_id="p001", bbox=[0, 0, .5, invalid])


def test_annotation_access_and_job_lifecycle(client):
    job = _job(client, _exam(client)["id"])
    url = f"/api/scan/jobs/{job['id']}/annotations"
    payload = {"annotations": [_annotation(job)]}
    assert client.put(url, json=payload).status_code == 409
    assert client.post(f"/api/scan/jobs/{job['id']}/confirm", json=_confirm(job)).status_code == 200
    client.headers.update(_headers("teacher2"))
    assert client.put(url, json=payload).status_code == 404
    client.headers.update(_headers("S001", "student"))
    assert client.put(url, json=payload).status_code == 403
    client.headers.update(_headers())
    client.app.state.scan_store.update(job["id"], kind="extract_exam")
    assert client.put(url, json=payload).status_code == 409


def test_annotations_cannot_point_to_another_students_page(client, monkeypatch):
    from grading import scan_engine
    results = iter([{"student_id": "S001"}, {"student_id": "S002"}])
    monkeypatch.setattr(scan_engine, "recognize_page", lambda *args: {
        **next(results), "items": [{"question_id": "PAPER1", "answer": "A", "bbox": [.1,.2,.8,.4]}]})
    job = _job(client, _exam(client)["id"], [("files", (f"p{i}.png", _png(), "image/png")) for i in (1, 2)])
    client.post(f"/api/scan/jobs/{job['id']}/confirm", json=_confirm(job))
    invalid = _annotation(job, page_id="p002")
    assert client.put(f"/api/scan/jobs/{job['id']}/annotations", json={"annotations": [invalid]}).status_code == 422
    raw = client.app.state.scan_store.get(job["id"])
    report = client.app.state.grade_store.get_exam("S001", raw["result"]["session_id"])
    paper = build_paper_context(raw, report, "PAPER1")
    assert [p["id"] for p in paper["pages"]] == ["p001"]
    assert {r["page_id"] for r in paper["regions"]} == {"p001"}


def test_multi_page_ocr_keeps_blank_and_continuation_regions(client, monkeypatch):
    from grading import scan_engine
    answers = iter(["", "int n;", "return 0;"])
    monkeypatch.setattr(scan_engine, "recognize_page", lambda *args: {
        "student_id": "S001", "items": [{"question_id": "PAPER1", "answer": next(answers),
                                            "bbox": [.1,.2,.8,.4], "confidence": .9}]})
    job = _job(client, _exam(client)["id"], [("files", (f"p{i}.png", _png(), "image/png")) for i in (1, 2, 3)])
    item = job["sheets"][0]["items"][0]
    assert item["answer"] == "int n;\nreturn 0;"
    assert item["page_id"] == "p002"  # Legacy primary location remains useful.
    assert [r["page_id"] for r in item["regions"]] == ["p001", "p002", "p003"]
    assert item["confidence"] == 0


def test_same_page_duplicate_keeps_every_ocr_region(monkeypatch):
    from api.routers.scanning import _safe_item
    from grading import scan_engine
    boxes = [[.1,.2,.3,.4], [.5,.6,.8,.9]]
    monkeypatch.setattr(scan_engine, "_vision_json", lambda *args: ({"items": [
        {"question_id": "Q1", "answer": "A", "bbox": box} for box in boxes]}, ""))
    result = scan_engine._vision_answers(b"unused", [{"id": "Q1"}])
    assert len(result["items"]) == 1
    clean = _safe_item(result["items"][0], "p001", {"Q1"})
    assert clean["regions"] == [{"page_id": "p001", "bbox": box} for box in boxes]


def test_confirmed_corrections_are_the_paper_evidence_and_original_ocr_survives(client):
    job = _job(client, _exam(client)["id"])
    payload = _confirm(job)
    payload["sheets"][0]["student_id"] = "S002"
    payload["sheets"][0]["items"][0]["answer"] = "B"
    assert client.post(f"/api/scan/jobs/{job['id']}/confirm", json=payload).status_code == 200
    public = client.get(f"/api/scan/jobs/{job['id']}").json()
    raw = client.app.state.scan_store.get(job["id"])
    assert raw["sheets"][0]["student_id"] == "S001"
    assert raw["sheets"][0]["items"][0]["answer"] == "A"
    assert public["sheets"][0]["student_id"] == "S002"
    assert public["sheets"][0]["items"][0]["answer"] == "B"
    report = client.app.state.grade_store.get_exam("S002", raw["result"]["session_id"])
    paper = build_paper_context(raw, report, "PAPER1")
    assert paper["student_answer"] == "B" and paper["student_id"] == "S002"
    assert paper["score"] == 0 and paper["correct"] == 0
    report["needs_review"] = [{"question_id": "PAPER1", "reason": "重新确认标准答案"}]
    pending = build_paper_context(raw, report, "PAPER1")
    assert pending["pending"] and pending["status"] == "review_pending"
    assert pending["grading_reason"] == "重新确认标准答案"


@pytest.mark.parametrize("tamper", ["session", "report_job", "report_student", "report_sheets", "answer", "sheet_student", "owner", "duplicate_sheet"])
def test_inconsistent_provenance_never_exposes_pages(client, tamper):
    job = _finished(client)
    raw = client.app.state.scan_store.get(job["id"])
    report = copy.deepcopy(client.app.state.grade_store.get_exam("S001", raw["result"]["session_id"]))
    if tamper == "session":
        raw["session_id"] = "other_exam"
    elif tamper == "report_job":
        report["scan_source"]["job_id"] = "job_" + "f" * 24
    elif tamper == "report_student":
        report["student_id"] = "S002"
    elif tamper == "report_sheets":
        report["scan_source"]["sheet_ids"] = ["p999"]
    elif tamper == "answer":
        report["submitted_answers"]["PAPER1"] = "B"
    elif tamper == "sheet_student":
        raw["confirmed_sheets"][0]["student_id"] = "S002"
    elif tamper == "owner":
        raw["owner"] = "teacher2"
    else:
        raw["confirmed_sheets"].append(copy.deepcopy(raw["confirmed_sheets"][0]))
    assert build_paper_context(raw, report, "PAPER1") is None


def test_page_shared_with_a_different_students_sheet_is_never_disclosed(client):
    job = _finished(client)
    raw = client.app.state.scan_store.get(job["id"])
    report = client.app.state.grade_store.get_exam("S001", raw["result"]["session_id"])
    foreign_sheet = copy.deepcopy(raw["confirmed_sheets"][0])
    foreign_sheet.update(id="p002", student_id="S002")
    raw["confirmed_sheets"].append(foreign_sheet)
    assert build_paper_context(raw, report, "PAPER1") is None


def test_unobserved_answer_does_not_acquire_a_fake_region(client, monkeypatch):
    from grading import scan_engine
    monkeypatch.setattr(scan_engine, "recognize_page", lambda *args: {"student_id": "S001", "items": []})
    job = _finished(client)
    report = client.app.state.grade_store.get_exam("S001", job["result"]["session_id"])
    paper = build_paper_context(client.app.state.scan_store.get(job["id"]), report, "PAPER1")
    assert paper["pages"] and paper["regions"] == []
