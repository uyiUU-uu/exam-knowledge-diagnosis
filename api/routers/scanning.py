"""Paper scans: private drafts -> teacher-confirmed transcription -> grading."""
import copy
import logging
import math
import os
import re
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field, field_validator

from api.security import require_student_or_teacher, require_teacher
from grading.grader import Grader
from grading.scan_store import ScanStore, now
from utils.student_id import parse_student_id

router = APIRouter(prefix="/api/scan", tags=["Paper Scanning"])
_initialization_lock = threading.Lock()
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="paper-scan")
_slots = threading.BoundedSemaphore(4)
_log = logging.getLogger(__name__)
MAX_FILE = 20 * 1024 * 1024
MAX_TOTAL = 80 * 1024 * 1024


class ScanQuestion(BaseModel):
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,40}$")
    label: str = Field(default="", max_length=100)
    type: Literal["choice", "single_choice", "multi_choice", "judge", "fill", "programming", "short_answer"]
    stem: str = Field(min_length=1, max_length=16000)
    options: dict[str, str] = Field(default_factory=dict, max_length=8)
    answer: str = Field(default="", max_length=16000)
    reference_answer: str = Field(default="", max_length=30000)
    kp_id: int | None = Field(default=None, ge=0)
    score: float = Field(default=1, gt=0, le=1000, allow_inf_nan=False)
    equivalents: list[str] = Field(default_factory=list, max_length=30)
    key_points: list[str] = Field(default_factory=list, max_length=30)
    test_cases: list[dict[str, str]] = Field(default_factory=list, max_length=20)

    @field_validator("stem")
    @classmethod
    def nonblank_stem(cls, value):
        if not value.strip():
            raise ValueError("题干不能为空")
        return value


class ExamDefinition(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    assessment_mode: Literal["scored", "correctness"] = "scored"
    questions: list[ScanQuestion] = Field(min_length=1, max_length=80)


class ConfirmItem(BaseModel):
    question_id: str
    answer: str = Field(default="", max_length=30000)
    confirmed: bool = False


class ConfirmSheet(BaseModel):
    id: str
    student_id: str = Field(min_length=1, max_length=80)
    items: list[ConfirmItem] = Field(min_length=1, max_length=80)


class Confirmation(BaseModel):
    sheets: list[ConfirmSheet] = Field(min_length=1, max_length=40)


class DraftSheet(ConfirmSheet):
    student_id: str = Field(default="", max_length=80)


class ScanDraft(BaseModel):
    sheets: list[DraftSheet] = Field(min_length=1, max_length=40)


class PaperAnnotation(BaseModel):
    model_config = {"extra": "forbid"}

    sheet_id: str = Field(pattern=r"^p[0-9]{3}$")
    question_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,40}$")
    page_id: str = Field(pattern=r"^p[0-9]{3}$")
    bbox: list[float] | None = Field(default=None, min_length=4, max_length=4)
    note: str = Field(default="", max_length=2000, strict=True)

    @field_validator("bbox", mode="before")
    @classmethod
    def valid_bbox(cls, value):
        if value is None:
            return None
        from grading.paper_annotations import valid_bbox
        if valid_bbox(value) is None:
            raise ValueError("批注区域需为有效的 0~1 坐标 [左,上,右,下]")
        return value


class PaperAnnotations(BaseModel):
    model_config = {"extra": "forbid"}

    annotations: list[PaperAnnotation] = Field(max_length=3200)


def _store(request):
    with _initialization_lock:
        if not hasattr(request.app.state, "scan_store"):
            root = os.environ.get("SCAN_DATA_DIR") or str(Path(__file__).resolve().parents[2] / "data" / "scans")
            request.app.state.scan_store = ScanStore(root)
        return request.app.state.scan_store


def _owner(claims):
    return str(claims.get("sub") or "demo")


def _owned(request, item_id):
    claims = require_teacher(request)
    try:
        item = _store(request).get(item_id)
    except ValueError:
        raise HTTPException(404, "扫描记录不存在")
    if not item or item.get("kind") == "personal_check" or (claims.get("role") != "admin" and item.get("owner") != _owner(claims)):
        raise HTTPException(404, "扫描记录不存在")
    return item


def _public_job(job):
    # Avoid returning accepted payloads twice; never expose local storage paths.
    result = {key: value for key, value in job.items() if key not in {"owner", "accepted_sheets", "review_draft"}}
    if job.get("status") == "review" and job.get("review_draft"):
        result["sheets"] = job["review_draft"]
    elif job.get("status") in {"grading", "done"} and job.get("confirmed_sheets"):
        # The graded paper must show the accepted correction, not stale OCR text.
        result["sheets"] = job["confirmed_sheets"]
    result.pop("confirmed_sheets", None)
    result.setdefault("annotations", [])
    return result


def _new_id(prefix):
    return prefix + "_" + uuid.uuid4().hex[:24]


@router.get("/status")
def status(request: Request):
    require_teacher(request)
    from grading.scan_engine import capability_status
    return {**capability_status(), "max_file_mb": 20, "max_files": 20, "max_pages": 40,
            "confirmation_required": True}


@router.get("/bank")
def bank(request: Request):
    require_teacher(request)
    from data.exam_bank import EXAM_QUESTIONS
    from utils.question_bank import QUESTIONS
    questions = copy.deepcopy(QUESTIONS + EXAM_QUESTIONS)
    for q in questions:
        q.setdefault("type", "single_choice")
        q.setdefault("score", 1)
        q.setdefault("label", q["id"])
    return {"questions": questions,
            "knowledge_points": [{"id": k, "name": node.name} for k, node in request.app.state.kg.nodes.items()]}


@router.get("/exams")
def exams(request: Request):
    claims = require_teacher(request)
    return {"exams": _store(request).list("exam", _owner(claims), claims.get("role") == "admin")}


@router.post("/exams")
def create_exam(payload: ExamDefinition, request: Request):
    claims = require_teacher(request)
    qs = [x.model_dump() for x in payload.questions]
    if len({q["id"] for q in qs}) != len(qs):
        raise HTTPException(422, "题号不能重复")
    for q in qs:
        if q["kp_id"] not in request.app.state.kg.nodes and not (payload.assessment_mode == "correctness" and q["kp_id"] is None):
            raise HTTPException(422, f"{q['id']} 需要选择有效知识点")
        if q["type"] == "choice":
            q["type"] = "single_choice"
        answer = q["answer"].strip()
        if payload.assessment_mode == "correctness":
            q["label"] = q["label"] or q["id"]
            continue
        if q["type"] in {"single_choice", "multi_choice"}:
            q["options"] = {str(k).upper(): v for k, v in q["options"].items()}
            if len(q["options"]) < 2 or any(not re.fullmatch("[A-H]", k) for k in q["options"]):
                raise HTTPException(422, f"{q['id']} 的选项需为 A-H，至少两个")
            answer = re.sub(r"[\s,、]", "", answer.upper())
            if not answer or any(c not in q["options"] for c in answer) or len(set(answer)) != len(answer):
                raise HTTPException(422, f"{q['id']} 的标准答案必须匹配选项")
            if q["type"] == "single_choice" and len(answer) != 1:
                raise HTTPException(422, f"{q['id']} 单选题只能有一个标准选项")
        elif q["type"] == "judge":
            from grading.objective_grader import _norm_tf
            if _norm_tf(answer) is None:
                raise HTTPException(422, f"{q['id']} 的判断题标准答案需为 对 或 错")
        elif q["type"] == "fill" and not answer:
            raise HTTPException(422, f"{q['id']} 的标准答案不能为空")
        elif q["type"] in {"programming", "short_answer"} and not q["reference_answer"].strip():
            raise HTTPException(422, f"{q['id']} 需要参考答案，供教师复核和语义判分")
        q["answer"] = answer
        q["label"] = q["label"] or q["id"]
        if sum(len(str(v)) for v in q.values()) > 70000:
            raise HTTPException(422, f"{q['id']} 的内容过长")
    return _store(request).save({"id": _new_id("exam"), "name": payload.name.strip(),
                                 "questions": qs, "assessment_mode": payload.assessment_mode,
                                 "owner": _owner(claims), "created_at": now()})


@router.get("/exams/{exam_id}/template")
def template(exam_id: str, request: Request, student_id: str = ""):
    exam = _owned(request, exam_id)
    if not exam_id.startswith("exam_"):
        raise HTTPException(404, "试卷不存在")
    if student_id:
        parse_student_id(student_id)
        require_student_or_teacher(request, student_id)
    from grading.scan_engine import create_template
    try:
        data = create_template(exam_id, exam["name"], exam["questions"], student_id)
    except (ValueError, RuntimeError, ImportError) as exc:
        raise HTTPException(422, str(exc))
    return Response(data, media_type="application/pdf", headers={
        "Content-Disposition": 'attachment; filename="paper-answer-sheet.pdf"', "Cache-Control": "no-store"})


async def _uploads(files):
    if not 1 <= len(files) <= 20:
        raise HTTPException(422, "一次上传 1-20 个图片或 PDF 文件")
    result, total = [], 0
    try:
        for file in files:
            name = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1][:160]
            if Path(name).suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp", ".pdf"}:
                raise HTTPException(415, "仅支持 JPG、PNG、WebP 和 PDF 扫描件")
            content = await file.read(MAX_FILE + 1)
            total += len(content)
            if not content or len(content) > MAX_FILE or total > MAX_TOTAL:
                raise HTTPException(413, "单文件需为 1 字节到 20MB，整批不超过 80MB")
            result.append((name, content))
    finally:
        for file in files:
            await file.close()
    return result


def _dispatch(fn, *args):
    if not _slots.acquire(blocking=False):
        raise HTTPException(429, "扫描任务较多，请稍后重试")
    def run():
        try:
            fn(*args)
        finally:
            _slots.release()
    try:
        _executor.submit(run)
    except Exception:
        _slots.release()
        raise


def _safe_item(item, page_id, known):
    qid = str(item.get("question_id", ""))
    if qid not in known:
        return None
    confidence = item.get("confidence", 0)
    try:
        confidence = float(confidence)
    except (ValueError, TypeError):
        confidence = 0
    if not math.isfinite(confidence):
        confidence = 0
    from grading.paper_annotations import valid_bbox
    bbox = valid_bbox(item.get("bbox"))
    warnings = item.get("warnings") or []
    if not isinstance(warnings, list):
        warnings = [str(warnings)]
    regions = [{"page_id": page_id, "bbox": bbox}]
    for region in item.get("regions", []) if isinstance(item.get("regions"), list) else []:
        if not isinstance(region, dict):
            continue
        box = valid_bbox(region.get("bbox"))
        candidate = {"page_id": page_id, "bbox": box}
        if box is not None and candidate not in regions:
            regions.append(candidate)
    return {"question_id": qid, "answer": str(item.get("answer") or "")[:30000],
            "confidence": max(0, min(1, confidence)), "bbox": bbox, "page_id": page_id,
            "regions": regions,
            "warnings": [str(w)[:500] for w in warnings[:10]]}


def _recognize(store, job_id, uploads):
    from grading import scan_engine
    try:
        job = store.update(job_id, status="recognizing", progress=0)
        pages = []
        for filename, content in uploads:
            for page in scan_engine.render_upload(content, filename):
                if len(pages) >= 40:
                    raise ValueError("整批最多 40 页，请拆分上传")
                page_id = f"p{len(pages) + 1:03d}"
                path = store.page_path(job_id, page_id)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(page["png"])
                pages.append({"id": page_id, "filename": filename, "width": page["width"], "height": page["height"]})
                store.update(job_id, pages=pages)
        if not pages:
            raise ValueError("文件没有可识别的页面")
        if job.get("kind") == "extract_exam":
            result = scan_engine.recognize_exam([store.page_path(job_id, p["id"]).read_bytes() for p in pages])
            if not result.get("questions"):
                raise ValueError("未识别到题目。请检查视觉模型配置、图片清晰度，或手动建立试卷。")
            store.update(job_id, status="review", progress=100, extracted_exam=result, warnings=result.get("warnings", []))
            return
        exam = job["exam"]
        known = {q["id"] for q in exam["questions"]}
        groups, warnings = {}, []
        for i, page in enumerate(pages):
            result = scan_engine.recognize_page(store.page_path(job_id, page["id"]).read_bytes(), exam["questions"], exam["id"])
            if result.get("blocked"):
                raise ValueError("答题纸与当前试卷或版本不匹配，请选择对应试卷重新上传")
            if job.get("student_id") and result.get("student_id"):
                try:
                    mismatch = parse_student_id(job["student_id"]) != parse_student_id(result["student_id"])
                except HTTPException:
                    mismatch = job["student_id"] != str(result["student_id"])
                if mismatch:
                    raise ValueError("指定学号与识别到的卷面学号不同，请核对后重新上传")
            sid = str(job.get("student_id") or result.get("student_id") or "").strip()[:80]
            key = sid or page["id"]
            sheet = groups.setdefault(key, {"id": page["id"], "student_id": sid, "items": [], "page_ids": []})
            sheet["page_ids"].append(page["id"])
            for item in result.get("items", []):
                clean = _safe_item(item, page["id"], known)
                if clean:
                    sheet["items"].append(clean)
            warnings.extend(str(w)[:500] for w in (result.get("warnings") or []))
            store.update(job_id, progress=round((i+1)/len(pages)*100))
        sheets = list(groups.values())
        for sheet in sheets:
            # Blank OCR is explicitly unresolved, never silently discarded.
            by_q = {}
            for item in sheet["items"]:
                prev = by_q.get(item["question_id"])
                if prev is None:
                    by_q[item["question_id"]] = item
                else:
                    # Keep every observed location, including blank OCR on an
                    # earlier page and continuations on later pages.
                    regions = prev["regions"] + [r for r in item["regions"] if r not in prev["regions"]]
                    if not prev["answer"] and item["answer"]:
                        item["regions"] = regions
                        by_q[item["question_id"]] = item
                    else:
                        prev["regions"] = regions
                        if prev["answer"] and item["answer"]:
                            prev["answer"] += "\n" + item["answer"]
                            prev["confidence"] = 0
                            prev["warnings"].append("同一题在多页出现，已拼接，请逐页核对是否续答或重复上传")
            for q in exam["questions"]:
                if q["id"] not in by_q:
                    by_q[q["id"]] = {"question_id": q["id"], "answer": "", "confidence": 0,
                        "bbox": None, "page_id": sheet["page_ids"][0], "regions": [],
                        "warnings": ["未识别到该题作答；请核对漏页、题号或确认未作答"]}
            sheet["items"] = [by_q[q["id"]] for q in exam["questions"]]
        store.update(job_id, status="review", sheets=sheets, progress=100, warnings=list(dict.fromkeys(warnings)))
    except Exception as exc:
        _log.exception("Scan recognition failed: %s", job_id)
        detail = str(exc) if isinstance(exc, ValueError) else "识别失败，请检查图片与模型配置后重试；原图已保留。"
        store.update(job_id, status="failed", error=detail[:600])


async def _start(request, files, exam=None, student_id=""):
    claims = require_teacher(request)
    if student_id:
        parse_student_id(student_id)
        require_student_or_teacher(request, student_id)
    uploads = await _uploads(files)
    store = _store(request)
    job = store.save({"id": _new_id("job"), "owner": _owner(claims), "created_at": now(),
        "kind": "answers" if exam else "extract_exam", "exam_id": exam["id"] if exam else None,
        "exam": exam, "student_id": student_id, "status": "queued", "progress": 0,
        "pages": [], "sheets": [], "annotations": [], "warnings": [], "error": None})
    try:
        _dispatch(_recognize, store, job["id"], uploads)
    except HTTPException:
        store.update(job["id"], status="failed", error="扫描任务较多，请重新上传")
        raise
    return _public_job(job)


@router.post("/extract-exam")
async def extract_exam(request: Request, files: list[UploadFile] = File(...)):
    require_teacher(request)
    from grading.scan_engine import capability_status
    if not capability_status().get("vision_available"):
        raise HTTPException(503, "普通试卷题目识别尚未配置视觉模型。可以从题库选择题目或手动建立试卷；模板涂卡识别无需模型。")
    return await _start(request, files)


@router.post("/jobs")
async def upload(request: Request, exam_id: str = Form(...), student_id: str = Form(""), files: list[UploadFile] = File(...)):
    exam = _owned(request, exam_id)
    if not exam_id.startswith("exam_"):
        raise HTTPException(404, "试卷不存在")
    return await _start(request, files, exam, student_id.strip())


@router.get("/jobs")
def jobs(request: Request):
    claims = require_teacher(request)
    entries = _store(request).list("job", _owner(claims), claims.get("role") == "admin", 30)
    return {"jobs": [{k: v for k, v in x.items() if k in {"id", "exam_id", "status", "kind", "created_at", "updated_at", "progress", "error"}}
                     for x in entries if x.get("kind") != "personal_check"]}


@router.get("/jobs/{job_id}")
def job_detail(job_id: str, request: Request):
    if not job_id.startswith("job_"):
        raise HTTPException(404, "任务不存在")
    job = _owned(request, job_id)
    if job.get("status") == "done" and job.get("result"):
        # Human review may have changed the persisted grade since this job ended.
        session_id = job["result"]["session_id"]
        entries = request.app.state.grade_store.get_session_exams(session_id)
        job["result"]["reports"] = list(entries.values())
    return _public_job(job)


@router.get("/jobs/{job_id}/pages/{page_id}")
def page_image(job_id: str, page_id: str, request: Request):
    job = _owned(request, job_id)
    if page_id not in {p["id"] for p in job.get("pages", [])}:
        raise HTTPException(404, "扫描页不存在")
    return FileResponse(_store(request).page_path(job_id, page_id), media_type="image/png",
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.put("/jobs/{job_id}/annotations")
def save_annotations(job_id: str, payload: PaperAnnotations, request: Request):
    """Replace a teacher's per-page question notes without changing grades."""
    store = _store(request)
    with store.lock:
        job = _owned(request, job_id)
        if job.get("status") != "done" or job.get("kind") != "answers":
            raise HTTPException(409, "只有已完成批改的学生答卷可以保存卷面批注")
        sheets = {s["id"]: s for s in job.get("sheets", [])}
        pages = {p["id"] for p in job.get("pages", [])}
        questions = {q["id"] for q in (job.get("exam") or {}).get("questions", [])}
        seen, annotations = set(), []
        for annotation in payload.annotations:
            sheet = sheets.get(annotation.sheet_id)
            if (not sheet or annotation.question_id not in questions or
                    annotation.question_id not in {i["question_id"] for i in sheet.get("items", [])} or
                    annotation.page_id not in pages or annotation.page_id not in sheet.get("page_ids", [])):
                raise HTTPException(422, "批注必须对应本答卷中的题目与原始页面")
            key = (annotation.sheet_id, annotation.question_id, annotation.page_id)
            if key in seen:
                raise HTTPException(422, "同一答卷、题目和页面只能保存一份批注")
            seen.add(key)
            clean = annotation.model_dump()
            clean["note"] = clean["note"].strip()
            if annotation.bbox is None and not clean["note"]:
                raise HTTPException(422, "未定位区域时请填写批注内容")
            annotations.append(clean)
        return _public_job(store.update(job_id, annotations=annotations))


@router.put("/jobs/{job_id}/draft")
def save_draft(job_id: str, payload: ScanDraft, request: Request):
    store = _store(request)
    with store.lock:
        job = _owned(request, job_id)
        if job.get("status") != "review" or job.get("kind") != "answers":
            raise HTTPException(409, "只有等待确认的学生作答可以保存草稿")
        expected = {s["id"]: s for s in job["sheets"]}
        if len(payload.sheets) != len(expected) or {s.id for s in payload.sheets} != set(expected):
            raise HTTPException(422, "草稿不能增加或遗漏答卷")
        draft = []
        for sheet in payload.sheets:
            original = copy.deepcopy(expected[sheet.id])
            items = {x.question_id: x for x in sheet.items}
            if len(items) != len(sheet.items) or set(items) != {x["question_id"] for x in original["items"]}:
                raise HTTPException(422, "草稿题目不完整或存在重复题号")
            original["student_id"] = sheet.student_id.strip()
            for item in original["items"]:
                current = items[item["question_id"]]
                item.update(answer=current.answer, confirmed=current.confirmed)
            draft.append(original)
        return _public_job(store.update(job_id, review_draft=draft))


def _grade_confirmed(store, job_id, state):
    try:
        job = store.get(job_id)
        questions = {q["id"]: q for q in job["exam"]["questions"]}
        grader = Grader(llm_client=state.grader.llm, lookup=questions.get, review_backend=state.review_queue)
        session = state.exam_sessions.create(job["exam"]["name"], source="paper_scan", owner_id=job.get('owner_id'))
        store.update(job_id, session_id=session["id"])
        reports = []
        for sheet in job["accepted_sheets"]:
            answers = {item["question_id"]: item["answer"] for item in sheet["items"]}
            if job["exam"].get("assessment_mode") == "correctness":
                from grading.paper_checker import check_submission
                report = check_submission(sheet["student_id"], questions, answers, state.grader.llm)
            else:
                report = grader.grade_submission(sheet["student_id"], answers, enqueue_review=False, session_id=session["id"])
            # Static code heuristics cannot establish a handwritten program's correctness.
            pending_ids = {x["question_id"] for x in report["needs_review"]}
            for program in report["programming"]:
                has_dynamic = (program.get("sandbox") or {}).get("executed") and (program.get("sandbox") or {}).get("total_cases", 0) > 0
                has_semantic = any(x.get("method") == "llm" and x.get("score") is not None
                                   for x in program.get("dimensions", {}).values())
                if not has_dynamic and not has_semantic and program["question_id"] not in pending_ids:
                    program["pending"] = True
                    program["note"] = "仅有静态代码检查，未获得沙箱测试或语义评分证据，请教师复核"
                    report["needs_review"].append({"question_id": program["question_id"], "qtype": "programming",
                        "answer": answers[program["question_id"]], "reason": program["note"], "auto_score": program.get("overall")})
                    pending_ids.add(program["question_id"])
            if pending_ids:
                report["answer_records"] = [r for r in report["answer_records"] if r["question_raw_id"] not in pending_ids]
                evidence = report.get("mastery_by_question", {})
                report["mastery_by_question"] = {q: v for q, v in evidence.items() if q not in pending_ids}
                merged = {}
                from grading.dimension_mapper import KPMastery, merge_kp_mastery
                for item in report["mastery_by_question"].values():
                    merge_kp_mastery(merged, {int(k): KPMastery(int(k), v["score"], v["weight"], v.get("source_dims", [])) for k, v in item.items()})
                report["kp_mastery"] = {str(k): v.to_dict() for k, v in merged.items()}
                report["enqueued_reviews"] = state.review_queue.enqueue(sheet["student_id"], report["needs_review"], session_id=session["id"])
            report.setdefault("question_snapshots", questions)
            report["submitted_answers"] = answers
            report["scan_source"] = {"job_id": job_id, "sheet_ids": sheet["sheet_ids"], "confirmed_by": job["owner"], "confirmed_at": job["confirmed_at"]}
            entry = state.grade_store.save_exam(sheet["student_id"], report, session["id"])
            # Persist the repository's JSON representation, not grader dataclasses.
            from fastapi.encoders import jsonable_encoder
            reports.append(jsonable_encoder(entry))
            store.update(job_id, progress=round(len(reports)/len(job["accepted_sheets"])*100))
        pending = any(r.get("needs_review") for r in reports)
        state.exam_sessions.set_status(session["id"], "review_pending" if pending else "diagnosed")
        store.update(job_id, status="done", progress=100, result={"session_id": session["id"], "reports": reports})
    except Exception:
        _log.exception("Scan grading failed: %s", job_id)
        store.update(job_id, status="failed", error="批改任务失败。识别与确认记录已保存；若已有部分成绩，请通过考试会话查看，勿重复导入。")


@router.post("/jobs/{job_id}/confirm")
def confirm(job_id: str, payload: Confirmation, request: Request):
    store = _store(request)
    with store.lock:
        job = _owned(request, job_id)
        if job.get("kind") != "answers":
            raise HTTPException(409, "题目识别草稿应先保存为试卷")
        # An identical retry never creates a second exam or duplicate grades.
        if job["status"] in {"grading", "done"}:
            return _public_job(job)
        if job["status"] != "review":
            raise HTTPException(409, "识别尚未完成，不能批改")
        expected_sheets = {s["id"]: s for s in job["sheets"]}
        if len(payload.sheets) != len(expected_sheets) or {s.id for s in payload.sheets} != set(expected_sheets):
            raise HTTPException(422, "需核对本批次全部答卷，不能重复或遗漏答卷")
        expected_qids = {q["id"] for q in job["exam"]["questions"]}
        grouped, normalized, confirmed_sheets = {}, {}, []
        for sheet in payload.sheets:
            sid = sheet.student_id.strip()
            numeric = parse_student_id(sid)
            if numeric in normalized and normalized[numeric] != sid:
                raise HTTPException(422, "同一学号使用了不同写法，请统一后确认")
            normalized[numeric] = sid
            require_student_or_teacher(request, sid)
            if len(sheet.items) != len(expected_qids) or {x.question_id for x in sheet.items} != expected_qids:
                raise HTTPException(422, "每份答卷需包含全部题目，不能增加、遗漏或重复题号")
            if not all(x.confirmed for x in sheet.items):
                raise HTTPException(422, "请核对并确认全部识别答案，包含空白和低置信度题目")
            if any("[?]" in x.answer for x in sheet.items):
                raise HTTPException(422, "作答中仍有无法辨认的 [?] 标记，请核对原图并校正；不能将未识别字符直接判错")
            confirmed_sheet = copy.deepcopy(expected_sheets[sheet.id])
            confirmed_sheet["student_id"] = sid
            confirmed_items = {item.question_id: item for item in sheet.items}
            for item in confirmed_sheet["items"]:
                accepted_item = confirmed_items[item["question_id"]]
                item.update(answer=accepted_item.answer, confirmed=True)
            confirmed_sheets.append(confirmed_sheet)
            group = grouped.setdefault(sid, {"student_id": sid, "sheet_ids": [], "answers": {}})
            group["sheet_ids"].append(sheet.id)
            for item in sheet.items:
                prev = group["answers"].get(item.question_id, "")
                if prev.strip() and item.answer.strip():
                    raise HTTPException(409, f"{sid} 的 {item.question_id} 有多份作答。请合并续答文本并清空重复项后确认")
                group["answers"][item.question_id] = prev if prev.strip() else item.answer
        accepted = [{"student_id": v["student_id"], "sheet_ids": v["sheet_ids"],
                     "items": [{"question_id": qid, "answer": answer} for qid, answer in v["answers"].items()]}
                    for v in grouped.values()]
        store.update(job_id, status="grading", progress=0, confirmed_at=now(),
                     accepted_sheets=accepted, confirmed_sheets=confirmed_sheets)
        try:
            _dispatch(_grade_confirmed, store, job_id, request.app.state)
        except HTTPException:
            store.update(job_id, status="review")
            raise
        return _public_job(store.get(job_id))
