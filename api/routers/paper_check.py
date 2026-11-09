"""Private personal paper correction without exams, scores, or training writes."""
import copy
import hashlib
import json
import re
from typing import Literal

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator

from api.security import require_authenticated
from api.routers.scanning import _store, _uploads, _dispatch, _new_id
from grading.scan_store import now
from grading.paper_annotations import valid_bbox
from grading import answer_paper

router = APIRouter(prefix="/api/paper-check", tags=["Personal Paper Correction"])


class Question(BaseModel):
    id: str = Field(pattern=r"^q[0-9]{3}$")
    label: str = Field(default="", max_length=100)
    type: Literal["single_choice", "multi_choice", "judge", "fill", "programming", "short_answer"]
    stem: str = Field(min_length=1, max_length=16000, strict=True)
    options: dict[str, str] = Field(default_factory=dict, max_length=8)
    student_answer: str = Field(default="", max_length=30000, strict=True)
    reference_answer: str = Field(default="", max_length=30000, strict=True)
    page_id: str = Field(pattern=r"^p[0-9]{3}$")
    bbox: list[float] | None = None
    content_complete: bool = Field(default=False, strict=True)

    @field_validator("stem")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("题干不能为空")
        return value

    @field_validator("options")
    @classmethod
    def valid_options(cls, value):
        if any(not re.fullmatch(r"[A-H]", k) or len(v) > 4000 for k, v in value.items()):
            raise ValueError("选项编号应为A-H，选项内容最长4000字符")
        return value

    @field_validator("bbox", mode="before")
    @classmethod
    def valid_box(cls, value):
        if value is not None and valid_bbox(value) is None:
            raise ValueError("区域必须为0到1的有效坐标[左,上,右,下]")
        return value


class Confirmation(BaseModel):
    model_config = {"extra": "forbid"}
    questions: list[Question] = Field(min_length=1, max_length=80)


class Annotation(BaseModel):
    model_config = {"extra": "forbid"}
    page_id: str = Field(pattern=r"^p[0-9]{3}$")
    bbox: list[float] | None = None
    note: str = Field(default="", max_length=2000, strict=True)

    @field_validator("bbox", mode="before")
    @classmethod
    def valid_box(cls, value):
        return Question.valid_box(value)


def _claims(request):
    claims = require_authenticated(request)
    if claims.get("role") not in {"student", "teacher", "admin", "demo"}:
        raise HTTPException(403, "当前账号不能使用试卷纠错")
    return claims


def _owner(claims):
    return str(claims.get("sub") or "demo")


def _owned(request, job_id):
    claims = _claims(request)
    try:
        item = _store(request).get(job_id)
    except ValueError:
        item = None
    # Even admins use only their own personal checks; teacher scans stay separate.
    if not item or item.get("kind") != "personal_check" or item.get("owner") != _owner(claims):
        raise HTTPException(404, "个人试卷不存在")
    return item


def _public(job):
    return {k: copy.deepcopy(v) for k, v in job.items()
            if k not in {"owner", "owner_role", "original_questions", "confirmation_hash"}}


@router.get("/status")
def status(request: Request):
    _claims(request)
    from grading.scan_engine import capability_status
    capability = capability_status()
    client = answer_paper.checking_client()
    available = bool(client.is_available() and client.config.base_url and client.config.model)
    return {"vision_available": capability["vision_available"], "checking_available": available,
        "pdf_available": capability["pdf_available"], "confirmation_required": True,
        "max_file_mb": 20, "max_files": 20, "max_pages": 40,
        "reason": "；".join(s for s in [
            "" if capability["vision_available"] else "请先在模型设置配置视觉识别服务，才能识别原卷题目与作答",
            "" if available else "未配置纠错模型；有参考答案的客观题仍可核对，其他题会标为待确认"] if s)}


@router.get("/jobs")
def jobs(request: Request):
    claims = _claims(request)
    entries = _store(request).list("job", _owner(claims), limit=10000)
    keys = {"id", "name", "kind", "status", "progress", "created_at", "updated_at", "error"}
    return {"jobs": [{k: v for k, v in job.items() if k in keys}
                     for job in entries if job.get("kind") == "personal_check"][:30]}


def _recognize(store, job_id, uploads):
    from grading.scan_engine import render_upload
    try:
        store.update(job_id, status="recognizing", progress=0)
        pages = []
        for filename, content in uploads:
            for page in render_upload(content, filename):
                if len(pages) >= 40:
                    raise ValueError("整张试卷最多40页，请拆分上传")
                pid = f"p{len(pages) + 1:03d}"
                path = store.page_path(job_id, pid)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(page["png"])
                pages.append({"id": pid, "filename": filename, "width": page["width"], "height": page["height"]})
                store.update(job_id, pages=pages)
        questions, warnings = [], []
        for i, page in enumerate(pages):
            result = answer_paper.recognize_answer_page(store.page_path(job_id, page["id"]).read_bytes(),
                                                       page["id"], len(questions))
            questions.extend(result["questions"])
            if len(questions) > 80:
                raise ValueError("一张试卷最多80题，请拆分上传")
            warnings.extend(result.get("warnings", []))
            store.update(job_id, progress=round((i + 1) / len(pages) * 100))
        if not questions:
            raise ValueError("没有识别到题目，请检查图片清晰度后重新上传")
        store.update(job_id, status="review", questions=questions, original_questions=questions,
                     progress=100, warnings=list(dict.fromkeys(warnings)))
    except Exception as exc:
        detail = str(exc) if isinstance(exc, ValueError) else "识别失败，请检查图片和模型配置；原图已保留"
        store.update(job_id, status="failed", error=detail[:600])


@router.post("/jobs")
async def upload(request: Request, files: list[UploadFile] = File(...)):
    claims = _claims(request)
    from grading.scan_engine import capability_status
    if not capability_status()["vision_available"]:
        raise HTTPException(503, "尚未配置视觉识别服务，请先在模型设置配置后上传试卷")
    uploads = await _uploads(files)
    store = _store(request)
    job = store.save({"id": _new_id("job"), "kind": "personal_check", "owner": _owner(claims),
        "owner_role": claims["role"], "name": uploads[0][0], "created_at": now(), "status": "queued",
        "progress": 0, "pages": [], "questions": [], "warnings": [], "error": None})
    try:
        _dispatch(_recognize, store, job["id"], uploads)
    except HTTPException:
        store.update(job["id"], status="failed", error="任务较多，请重新上传")
        raise
    return _public(store.get(job["id"]))


@router.get("/jobs/{job_id}")
def job_detail(job_id: str, request: Request):
    return _public(_owned(request, job_id))


@router.get("/jobs/{job_id}/pages/{page_id}")
def page_image(job_id: str, page_id: str, request: Request):
    job = _owned(request, job_id)
    if page_id not in {p["id"] for p in job.get("pages", [])}:
        raise HTTPException(404, "原卷页面不存在")
    path = _store(request).page_path(job_id, page_id)
    if not path.is_file():
        raise HTTPException(404, "原卷页面不存在")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "no-store",
                                                             "X-Content-Type-Options": "nosniff"})


def _check(store, job_id):
    from grading.paper_checker import check_answer
    try:
        job = store.get(job_id)
        client = None
        for i, question in enumerate(job["questions"]):
            incomplete = answer_paper.incomplete_check(question)
            if incomplete:
                question["checking"] = incomplete
            else:
                if client is None:
                    client = answer_paper.checking_client()
                question["checking"] = check_answer(question, question["student_answer"], client)
            store.update(job_id, questions=job["questions"], progress=round((i + 1) / len(job["questions"]) * 100))
        store.update(job_id, status="done", checked_at=now(), progress=100)
    except Exception:
        store.update(job_id, status="failed", error="纠错过程失败，原卷与已确认的作答已保留，请重新上传或稍后重试")


@router.post("/jobs/{job_id}/confirm")
def confirm(job_id: str, payload: Confirmation, request: Request):
    store = _store(request)
    submitted = [q.model_dump() for q in payload.questions]
    digest = hashlib.sha256(json.dumps(sorted(submitted, key=lambda q: q["id"]),
        ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    with store.lock:
        job = _owned(request, job_id)
        if job.get("status") in {"grading", "done"} and job.get("confirmation_hash") == digest:
            return _public(job)
        if job.get("status") != "review":
            raise HTTPException(409, "只有待核对的识别结果可以提交纠错")
        known = {q["id"]: q for q in job["questions"]}
        ids = [q["id"] for q in submitted]
        if len(set(ids)) != len(ids) or set(ids) != set(known):
            raise HTTPException(422, "请核对全部已识别题目，不能增加、遗漏或重复题号")
        accepted = []
        for question in submitted:
            original = known[question["id"]]
            if question["page_id"] != original["page_id"]:
                raise HTTPException(422, "题目必须关联识别时的原卷页面")
            if "[?]" in json.dumps({k: question[k] for k in ("stem", "options", "student_answer", "reference_answer")}, ensure_ascii=False):
                raise HTTPException(422, "请先核对并修正[?]无法辨认的字符")
            row = {**original, **question}
            if row["reference_answer"] != original.get("reference_answer", ""):
                row["reference_source"] = "user_provided" if row["reference_answer"] else "missing"
            accepted.append(row)
        previous = job["questions"]
        store.update(job_id, status="grading", questions=accepted, confirmation_hash=digest,
                     confirmed_at=now(), progress=0, error=None)
        try:
            _dispatch(_check, store, job_id)
        except HTTPException:
            store.update(job_id, status="review", questions=previous, confirmation_hash=None)
            raise
    return _public(store.get(job_id))


@router.put("/jobs/{job_id}/questions/{question_id}/annotation")
def annotation(job_id: str, question_id: str, payload: Annotation, request: Request):
    store = _store(request)
    with store.lock:
        job = _owned(request, job_id)
        if job.get("status") not in {"review", "done"}:
            raise HTTPException(409, "请等待识别或纠错完成后再保存批注")
        question = next((q for q in job["questions"] if q["id"] == question_id), None)
        if question is None:
            raise HTTPException(404, "题目不存在")
        if payload.page_id != question["page_id"] or payload.page_id not in {p["id"] for p in job["pages"]}:
            raise HTTPException(422, "批注只能保存到该题对应的原卷页面")
        question["bbox"] = payload.bbox
        question["annotation"] = {**payload.model_dump(), "note": payload.note.strip()}
        return _public(store.update(job_id, questions=job["questions"]))


def resolve_context(request, job_id, question_id):
    """Server-resolved material; the chat cannot inject a different paper/answer."""
    job = _owned(request, job_id)
    if job.get("status") != "done":
        raise HTTPException(409, "请先核对识别结果并完成纠错，再讨论原题")
    q = next((q for q in job["questions"] if q["id"] == question_id), None)
    if q is None:
        raise HTTPException(404, "原卷题目不存在")
    check = copy.deepcopy(q.get("checking") or {})
    grade = {"verdict": check.get("verdict", "uncertain"), "detail": check.get("reason", ""),
             "needs_review": check.get("verdict") == "uncertain"}
    sid = job["owner"] if job.get("owner_role") == "student" else None
    pages = [{**p, "url": f"/api/paper-check/jobs/{job_id}/pages/{p['id']}"}
             for p in job["pages"] if p["id"] == q["page_id"]]
    paper = {"source": "personal_check", "job_id": job_id, "session_id": job_id,
        "student_id": sid or "self", "question_id": q["id"], "label": q["label"], "exam_name": job["name"],
        "pages": pages, "regions": [{"page_id": q["page_id"], "bbox": q.get("bbox"),
                                    "note": (q.get("annotation") or {}).get("note", "")}],
        "note": (q.get("annotation") or {}).get("note", ""), "student_answer": q["student_answer"],
        "grading": grade, "grading_reason": check.get("reason", ""), "pending": grade["needs_review"]}
    return {"origin": "personal_paper_check", "student_id": sid, "question_id": q["id"],
        "question_text": q["stem"], "question_type": q["type"], "options": copy.deepcopy(q["options"]),
        "student_answer": q["student_answer"], "reference_answer": q["reference_answer"],
        "checking": check, "suggested_correction": check.get("correction", ""), "grading": grade,
        "incomplete": bool(q.get("incomplete")), "content_complete": bool(q.get("content_complete")),
        "assessment_mode": "correctness", "kp_ids": [], "paper": paper}
