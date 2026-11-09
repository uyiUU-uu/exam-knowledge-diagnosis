"""Trusted, student-scoped provenance for annotations on an original exam scan.

No image contents are inferred here. Coordinates are observations from OCR or
explicit teacher corrections; a missing location always remains missing.
"""
import copy
import math
import re

from fastapi import HTTPException
from utils.student_id import parse_student_id


def valid_bbox(value):
    """Return a normalized rectangle or None; booleans/strings are not numbers."""
    if (not isinstance(value, (list, tuple)) or len(value) != 4 or
            any(isinstance(v, bool) or not isinstance(v, (int, float)) or
                not math.isfinite(v) or not 0 <= v <= 1 for v in value)):
        return None
    return list(value) if value[0] < value[2] and value[1] < value[3] else None


def _student(value):
    try:
        return parse_student_id(value)
    except HTTPException:
        return None


def _identifier(value, pattern):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def _item_regions(item):
    if "regions" in item:
        return item["regions"] if isinstance(item["regions"], list) else []
    # Read legacy OCR without inventing rectangles for unlocated answers.
    return [{"page_id": item.get("page_id"), "bbox": item.get("bbox")}]


def build_paper_context(job, report, question_id, kp_names=None):
    """Resolve an immutable report to this student's pages and current notes.

    Reports are already authorization-checked by callers. This function still
    verifies the job/session/sheet/student chain before disclosing page IDs.
    Returns None when provenance is missing, inconsistent, or ambiguous.
    """
    if not isinstance(job, dict) or not isinstance(report, dict):
        return None
    job_id = job.get("id")
    source = report.get("scan_source") or {}
    if not isinstance(source, dict) or not isinstance(job.get("result") or {}, dict):
        return None
    if (job.get("kind") != "answers" or job.get("status") != "done" or
            not _identifier(job_id, r"job_[a-f0-9]{24}") or
            source.get("job_id") != job_id):
        return None
    if job.get("owner") and source.get("confirmed_by") != job["owner"]:
        return None
    sessions = [value for value in (job.get("session_id"), (job.get("result") or {}).get("session_id")) if value]
    if not sessions or not report.get("session_id") or any(value != report["session_id"] for value in sessions):
        return None
    student = _student(report.get("student_id"))
    sheet_ids = source.get("sheet_ids")
    if (student is None or not isinstance(sheet_ids, list) or not sheet_ids or
            any(not _identifier(sid, r"p[0-9]{3}") for sid in sheet_ids) or
            len(set(sheet_ids)) != len(sheet_ids)):
        return None
    snapshots = report.get("question_snapshots") or {}
    exam = job.get("exam") or {}
    if not isinstance(snapshots, dict) or not isinstance(exam, dict):
        return None
    question = snapshots.get(question_id)
    if (not isinstance(question, dict) or
            question_id not in {q.get("id") for q in exam.get("questions", []) if isinstance(q, dict)}):
        return None
    original_sheets = job.get("sheets") or []
    sheets = job.get("confirmed_sheets") or original_sheets
    if not isinstance(sheets, list):
        return None
    by_sheet = {sheet.get("id"): sheet for sheet in sheets if isinstance(sheet, dict)}
    if len(by_sheet) != len(sheets):
        return None
    if any(sid not in by_sheet for sid in sheet_ids):
        return None
    selected = [by_sheet[sid] for sid in sheet_ids]
    accepted = [s for s in job.get("accepted_sheets", [])
                if isinstance(s, dict) and _student(s.get("student_id")) == student and
                set(s.get("sheet_ids") or []) == set(sheet_ids)]
    if job.get("accepted_sheets") and len(accepted) != 1:
        return None
    # Accepted confirmation also supports legacy jobs where original OCR had
    # the wrong/missing student number and no confirmed_sheets snapshot exists.
    if any(_student(sheet.get("student_id")) != student for sheet in selected):
        if job.get("confirmed_sheets") or len(accepted) != 1:
            return None
    if len(accepted) == 1:
        confirmed_answer = next((i.get("answer") for i in accepted[0].get("items", [])
                                 if i.get("question_id") == question_id), None)
        if confirmed_answer != (report.get("submitted_answers") or {}).get(question_id):
            return None
    elif job.get("confirmed_sheets"):
        # A confirmed snapshot without its matching accepted grading payload
        # cannot establish which correction actually produced this report.
        return None
    pages = {}
    for page in job.get("pages", []):
        if not isinstance(page, dict) or not _identifier(page.get("id"), r"p[0-9]{3}"):
            continue
        if page["id"] in pages:
            return None
        pages[page["id"]] = {key: page.get(key) for key in ("id", "width", "height")}
    allowed = {pid for sheet in selected for pid in sheet.get("page_ids", []) if pid in pages}
    # A page assigned to a different student's sheet is unsafe even if a
    # corrupted record also lists it on the selected student's sheet.
    for sheet in sheets:
        if not isinstance(sheet, dict) or sheet.get("id") in sheet_ids:
            continue
        if _student(sheet.get("student_id")) != student:
            allowed.difference_update(sheet.get("page_ids") or [])
    if not allowed:
        return None
    regions, notes = [], []
    annotations = job.get("annotations") or []
    for sheet in selected:
        sheet_pages = set(sheet.get("page_ids") or []) & allowed
        item = next((i for i in sheet.get("items", []) if i.get("question_id") == question_id), None)
        if item is None:
            return None
        overrides = {a.get("page_id"): a for a in annotations if isinstance(a, dict) and
                     a.get("sheet_id") == sheet["id"] and a.get("question_id") == question_id and
                     a.get("page_id") in sheet_pages}
        observed = {}
        for region in _item_regions(item):
            if not isinstance(region, dict) or region.get("page_id") not in sheet_pages:
                continue
            pid = region["page_id"]
            box = valid_bbox(region.get("bbox"))
            observed.setdefault(pid, [])
            if box is not None and box not in observed[pid]:
                observed[pid].append(box)
        for pid in dict.fromkeys([*observed, *overrides]):
            override = overrides.get(pid) or {}
            note = str(override.get("note") or "")[:2000].strip()
            corrected = valid_bbox(override.get("bbox"))
            # A note-only override restores observed OCR locations; null never
            # creates a rectangle where neither source supplied one.
            boxes = [corrected] if corrected is not None else (observed.get(pid) or [None])
            for box in boxes:
                candidate = {"page_id": pid, "bbox": box, "note": note}
                if candidate not in regions:
                    regions.append(candidate)
            if note and note not in notes:
                notes.append(note)
    grading_rows = ((report.get("objective") or {}).get("results", []) +
                    report.get("programming", []) + report.get("short_answer", []))
    grade = next((copy.deepcopy(r) for r in grading_rows if r.get("question_id") == question_id), {})
    review = next((r for r in report.get("needs_review", []) if r.get("question_id") == question_id), None)
    pending = bool(review or grade.get("pending") or grade.get("needs_review") or grade.get("provisional"))
    if review:
        grade["needs_review"] = True
        grade["review_reason"] = review.get("reason", "待教师复核")
    reason = ((review or {}).get("reason") or grade.get("detail") or grade.get("reason") or grade.get("note") or "")
    answer = (report.get("submitted_answers") or {}).get(question_id)
    if answer is None:
        answer = grade.get("given")
    result = {"job_id": job_id, "session_id": report["session_id"], "exam_name": exam.get("name", ""),
              "student_id": report.get("student_id"), "question_id": question_id,
              "label": question.get("label") or question_id,
              "sheet_ids": list(sheet_ids), "pages": [p for pid, p in pages.items() if pid in allowed],
              "regions": regions, "note": "\n".join(notes), "student_answer": answer,
              "confirmed_at": source.get("confirmed_at") or job.get("confirmed_at"),
              "pending": pending, "status": "review_pending" if pending else "graded",
              "grading_reason": str(reason), "grading": grade,
              "score": grade.get("score"), "max_score": grade.get("max_score", question.get("score")),
              "correct": grade.get("correct")}
    if kp_names:
        result["knowledge_points"] = copy.deepcopy(kp_names)
    return result
