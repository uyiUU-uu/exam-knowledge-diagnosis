"""
AI 智能讲解路由（tutor）
================================
提供题目拍照识别、质量体检、讲解脚本生成、交互练习判定等接口。
通过 app.state 共享知识图谱与 LLM 客户端（由 server.py lifespan 注入）。
"""
import asyncio
import os
import re
import threading
import time
import weakref
from contextlib import aclosing
from typing import Optional, List, Dict, Any, Union, Literal

from fastapi import APIRouter, UploadFile, File, HTTPException, Request, Body, Query
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field, ConfigDict

from tutor import checker, explainer, grader, exercise, vision
from tutor import video_jobs
from utils.progress_tracker import tracker
from api.security import require_student_or_teacher, require_admin
from api.routers.auth import _claims
from tutor import runtime, dialogue, streaming
from tutor.session_store import sessions

router = APIRouter()

# ==================== 讲解会话统计（内存计数，服务重启后归零） ====================
_tutor_stats = {
    "explanation_count": 0,
    "exercise_attempted": 0,
    "exercise_correct": 0,
    "video_requested": 0,
    "video_done": 0,
    "by_kp": {},  # {kp_id: count}
}


def _stat_explain(kp_ids: List[int]):
    _tutor_stats["explanation_count"] += 1
    for k in kp_ids or []:
        _tutor_stats["by_kp"][str(k)] = _tutor_stats["by_kp"].get(str(k), 0) + 1


def _stat_exercise(correct: Optional[int]):
    _tutor_stats["exercise_attempted"] += 1
    if correct == 1:
        _tutor_stats["exercise_correct"] += 1


# ==================== 请求模型 ====================

class ExplainReq(BaseModel):
    question_text: str = Field(default="", max_length=20000)
    options: Optional[Union[List[str], Dict[str, str]]] = None
    student_answer: Optional[str] = Field(default=None, max_length=20000)
    student_id: Optional[str] = None
    kp_id: Optional[int] = None
    kp_ids: Optional[List[int]] = None
    source_question_id: Optional[str] = Field(default=None, max_length=128)
    error_pattern: Optional[str] = None
    reference_answer: Optional[str] = Field(default=None, max_length=20000)
    exam_session_id: Optional[str] = Field(default=None, max_length=100)
    paper_check_job_id: Optional[str] = Field(default=None, pattern=r"^job_[0-9a-f]{24}$")


class PracticeCheckReq(BaseModel):
    exercise_id: str
    student_input: str
    student_id: Optional[str] = None


# ==================== 共享状态访问 ====================

def _get_kg(request: Request):
    return getattr(request.app.state, "tutor_kg", None)


def _get_llm(request: Request):
    return getattr(request.app.state, "tutor_llm_override", None) or runtime.llm_client()


def _identity(request: Request):
    if os.getenv("AUTH_REQUIRED", "false").lower() != "true":
        return {"sub": "demo", "role": "demo"}
    claims = _claims(request)
    if claims.get("role") == "student":
        require_student_or_teacher(request, claims["sub"])
    return claims


def _sessions(request):
    return getattr(request.app.state, "tutor_sessions", sessions)


def _owned_session(request, session_id):
    claims = _identity(request)
    try:
        item = _sessions(request).get(session_id)
    except ValueError:
        raise HTTPException(404, "讲解会话不存在")
    if not item:
        raise HTTPException(404, "讲解会话不存在")
    if item["owner"] != str(claims["sub"]) and (claims.get("role") != "admin" or item["context"].get("origin") == "personal_paper_check"):
        raise HTTPException(403, "只能读取自己的讲解会话")
    if item["context"].get("student_id"):
        require_student_or_teacher(request, item["context"]["student_id"])
    return item


def _fuzzy_match_kp(kg, candidate_names: List[str], top_k: int = 3) -> List[Dict]:
    """将视觉模型输出的候选知识点名与知识图谱节点名做模糊匹配。"""
    if kg is None or not candidate_names:
        return []
    import difflib
    kp_names = {kp.id: kp.name for kp in kg.nodes.values()}
    scored: List[tuple] = []
    for cname in candidate_names:
        for kid, kname in kp_names.items():
            score = difflib.SequenceMatcher(None, cname, kname).ratio()
            if score > 0.3:
                scored.append((score, kid, kname))
    scored.sort(key=lambda x: -x[0])
    seen = set()
    result = []
    for score, kid, kname in scored:
        if kid in seen:
            continue
        seen.add(kid)
        result.append({"kp_id": kid, "name": kname, "score": round(score, 3)})
        if len(result) >= top_k:
            break
    return result


def _auto_match_kp(kg, question_text: str) -> List[int]:
    """根据题目文本自动匹配知识点。
    优先级：exam_bank 题干精确匹配 > 知识点名核心词命中 > 模糊匹配 Top-1。
    """
    if not question_text:
        return []
    import difflib
    # 1. exam_bank 题干匹配（已知题目直接命中其 kp_id）
    try:
        from data.exam_bank import get_exam_questions
        for q in get_exam_questions():
            if q.get("stem") and difflib.SequenceMatcher(None, q["stem"], question_text).ratio() > 0.7:
                return [q["kp_id"]]
    except Exception:
        pass
    if kg is None:
        return []
    kp_items = [(kp.id, kp.name) for kp in kg.nodes.values()]
    # 2. 知识点名核心词命中（取括号外部分）
    for kid, kname in kp_items:
        core = kname.split("(")[0].strip()
        if core and core in question_text:
            return [kid]
    # 3. 模糊匹配取最高分
    best = None
    best_score = 0.0
    for kid, kname in kp_items:
        score = difflib.SequenceMatcher(None, question_text, kname).ratio()
        if score > best_score:
            best_score = score
            best = kid
    if best and best_score > 0.15:
        return [best]
    return []


# ==================== 接口 ====================

@router.post("/photo")
async def tutor_photo(file: UploadFile = File(...), request: Request = None):
    """拍照识别题目：返回识别文本 + 质量体检 + 候选知识点。"""
    _identity(request)
    content = await file.read(vision.MAX_SIZE_BYTES + 1)
    # Reuse scan image validation, orientation correction and pixel limits.
    from grading.scan_engine import render_upload
    if len(content) > vision.MAX_SIZE_BYTES:
        raise HTTPException(413, "图片超过 10MB，请压缩后重试")
    try:
        rendered = await asyncio.to_thread(render_upload, content, file.filename or "photo.png")
    except (ValueError, OSError) as exc:
        raise HTTPException(422, str(exc))
    if len(rendered) != 1:
        raise HTTPException(422, "讲解识题请上传单页图片")
    recog = await asyncio.to_thread(vision.recognize_question, rendered[0]["png"], "image/png")
    kg = _get_kg(request) if request else None
    if not recog["ok"]:
        return {
            "ok": False,
            "ocr_text": "",
            "validation": {"level": "error", "issues": [recog["reason"]], "question_type": "unknown"},
            "kp_candidates": [],
            "reason": recog["reason"],
        }
    # 质量体检（规则模式，歧义检测需 LLM）
    llm = _get_llm(request) if request else None
    validation = await asyncio.to_thread(checker.check_question, recog["text"], recog.get("options"), llm)
    kp_cands = _fuzzy_match_kp(kg, recog.get("kp_candidates", []))
    return {
        "ok": True,
        "ocr_text": recog["text"],
        "validation": validation,
        "kp_candidates": kp_cands,
        "options": recog.get("options"),
        "student_answer": recog.get("student_answer"),
        "requires_confirmation": True,
    }


@router.post("/explain")
async def tutor_explain(req: ExplainReq, request: Request = None):
    """生成讲解脚本（+可选批改）。LLM 调用放入线程池避免阻塞。"""
    claims = _identity(request)
    if "[?]" in req.question_text or "[?]" in (req.student_answer or ""):
        raise HTTPException(422, "识别结果仍有 [?]，请对照原图补全后再生成讲解")
    if claims.get("role") == "student" and not req.student_id:
        req = req.model_copy(update={"student_id": claims["sub"]})
    if req.student_id:
        require_student_or_teacher(request, req.student_id)
    llm = _get_llm(request) if request else None
    kg = _get_kg(request) if request else None

    context = dialogue.evidence_context(req, request, claims)
    target_kps = context["kp_ids"]

    # 未指定知识点时，按题目文本自动匹配（关键词 + 知识点名模糊匹配）
    if not target_kps and context["question_text"]:
        target_kps = _auto_match_kp(kg, context["question_text"])
    context["kp_ids"] = target_kps

    # 批改（仅当有学生作答时）
    grading_result = context.get("grading")
    if grading_result is None and context.get("student_answer") is not None:
        from tutor.checker import classify_question
        qtype = context.get("question_type") or classify_question(context["question_text"], context["options"])
        qtype = {"single_choice": "choice", "short": "short_answer"}.get(qtype, qtype)
        grading_result = await asyncio.to_thread(
            grader.grade_question,
            context["question_text"], qtype, context["student_answer"],
            context["reference_answer"], context["options"], llm,
        )
        if not context.get("reference_answer"):
            grading_result["needs_review"] = True
            grading_result["provisional"] = True
        context["grading"] = grading_result

    # 生成讲稿（传入匹配后的 target_kps）
    script = await asyncio.to_thread(
        explainer.generate_script,
        question_text=context["question_text"], kp_ids=target_kps, llm_client=llm,
        evidence_context=context,
    )
    script["steps"] = dialogue.paper_steps(script.get("steps", []), context)

    # 配套练习（取第一个目标知识点）
    exercises = []
    if target_kps:
        exercises = exercise.get_exercises(target_kps[0], count=2)

    # 统计
    _stat_explain(target_kps)
    session = await asyncio.to_thread(_sessions(request).create, claims["sub"], context, script, exercises)

    return {
        "script": session["script"],
        "exercises": exercises,
        "grading": grading_result,
        "kp_ids": target_kps,
        "evidence": context,
        "session_id": session["id"],
    }


@router.post("/practice/check")
async def tutor_practice_check(req: PracticeCheckReq, request: Request = None):
    """交互练习判定 + 错解引导，并将作答结果回灌认知诊断（需 student_id）。"""
    claims = _identity(request)
    if claims.get("role") == "student" and not req.student_id:
        req = req.model_copy(update={"student_id": claims["sub"]})
    if req.student_id:
        require_student_or_teacher(request, req.student_id)
    # 练习题库：exam_bank（按 id 匹配）
    from data.exam_bank import get_exam_question_by_id
    ex = get_exam_question_by_id(req.exercise_id)
    if ex is None:
        # 预置/通用题兜底
        try:
            match = re.fullmatch(r"(?:preset|generic)_(\d+)", req.exercise_id)
            if not match:
                raise ValueError("invalid exercise id")
            kid = int(match.group(1))
            ex = next(item for item in exercise.get_exercises(kid, count=1)
                      if item.get("id") == req.exercise_id)
        except Exception:
            raise HTTPException(status_code=404, detail=f"题目不存在: {req.exercise_id}")
    result = exercise.check_answer(ex, req.student_input)

    # 统计
    _stat_exercise(result.get("correct"))

    # 回灌认知诊断：有 student_id 时记录做题行为，供诊断模型/进步曲线使用
    if (req.student_id and result.get("correct") in (0, 1)
            and not result.get("pending") and not result.get("needs_review")):
        try:
            from utils.student_id import parse_student_id
            sid = parse_student_id(req.student_id)
        except (ValueError, TypeError):
            sid = None
        if sid is not None:
            kp_ids = [ex.get("kp_id")] if ex.get("kp_id") is not None else []
            getattr(request.app.state, "tracker", tracker).add_practice(
                student_id=sid,
                question_id=str(req.exercise_id),
                kp_ids=kp_ids,
                correct=bool(result["correct"]),
                duration_sec=0,
                student_answer=req.student_input,
            )
    return result


@router.get("/status")
async def tutor_status(request: Request):
    claims = _identity(request)
    result = runtime.status()
    result["can_configure"] = claims.get("role") == "admin"
    if not result["can_configure"]:
        result.pop("config", None)
    return result


@router.get("/guide")
async def tutor_guide():
    return FileResponse(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
                                    "TUTOR_CLASSROOM_GUIDE.md"), media_type="text/plain; charset=utf-8")


@router.post("/question/detail")
async def tutor_question_detail(req: ExplainReq, request: Request):
    """Read trusted analysis without creating a lesson or invoking a paid model."""
    claims = _identity(request)
    if claims.get("role") == "student":
        req.student_id = req.student_id or claims["sub"]
    if req.student_id:
        require_student_or_teacher(request, req.student_id)
    if not req.source_question_id:
        raise HTTPException(422, "请选择已批改题目或题库题目")
    context = dialogue.evidence_context(req, request, claims)
    return {"evidence": context, "steps": dialogue.offline_steps(context),
            "source": "saved_evidence"}


@router.get("/questions")
async def tutor_graded_questions(request: Request, student_id: Optional[str] = None):
    claims = _identity(request)
    student_id = student_id or (claims["sub"] if claims.get("role") == "student" else None)
    if not student_id:
        raise HTTPException(422, "请先填写学生学号")
    require_student_or_teacher(request, student_id)
    entry = None
    store = getattr(request.app.state, "grade_store", None)
    if store:
        entry = dialogue.saved_exam(store, student_id, claims=claims)
    return {"questions": [{"question_id": key, "stem": q.get("stem", ""),
                           "reference_answer": q.get("reference_answer") or q.get("answer"),
                           "student_id": student_id, "exam_session_id": entry.get("session_id")}
                          for key, q in (entry or {}).get("question_snapshots", {}).items()]}


class PaperRevision(BaseModel):
    answer: str = Field(min_length=1, max_length=20000)


@router.post("/sessions/{session_id}/recheck")
async def recheck_paper_answer(session_id: str, payload: PaperRevision, request: Request):
    item = _owned_session(request, session_id)
    context = item["context"]
    if not context.get("paper"):
        raise HTTPException(422, "请从原卷题目进入后再检查修改后的作答")
    from grading.paper_checker import check_answer
    from grading.answer_paper import checking_client, incomplete_check
    question = {"stem": context["question_text"], "options": context.get("options"),
                "type": context.get("question_type"), "reference_answer": context.get("reference_answer"),
                "incomplete": context.get("incomplete", False), "content_complete": context.get("content_complete", False)}
    store = _sessions(request)
    if not store.begin(session_id):
        raise HTTPException(409, "正在回答上一条问题，请稍后检查新作答")
    try:
        result = incomplete_check(question)
        if result is None:
            client = getattr(getattr(request.app.state, "grader", None), "llm", None)
            if client is None or not client.is_available():
                client = checking_client()
            result = await asyncio.to_thread(check_answer, question, payload.answer, client)
        item = store.get(session_id)
        item["context"]["latest_revision"] = {"answer": payload.answer, "checking": result}
        item["messages"].extend([
            {"role": "user", "text": "我修改后的作答：" + payload.answer},
            {"role": "assistant", "text": "修改后作答检查：" + result["reason"] + "\n" + result["correction"]}])
        store.save(item)
        return {"checking": result, "original_answer": context.get("student_answer"), "revised_answer": payload.answer}
    finally:
        store.end(session_id)


@router.get("/paper/{job_id}/pages/{page_id}")
async def tutor_paper_page(job_id: str, page_id: str, request: Request,
                           student_id: str = Query(min_length=1, max_length=80),
                           exam_session_id: str = Query(min_length=1, max_length=100),
                           question_id: str = Query(min_length=1, max_length=128)):
    """Authorize a single student's exam page through current saved evidence."""
    claims = _identity(request)
    require_student_or_teacher(request, student_id)
    context = dialogue.evidence_context(ExplainReq(student_id=student_id,
        source_question_id=question_id, exam_session_id=exam_session_id), request, claims)
    paper = context.get("paper") or {}
    if (paper.get("job_id") != job_id or
            page_id not in {page["id"] for page in paper.get("pages", [])}):
        raise HTTPException(404, "本题的原始答卷页不存在")
    from api.routers.scanning import _store
    try:
        path = _store(request).page_path(job_id, page_id)
    except ValueError:
        raise HTTPException(404, "本题的原始答卷页不存在")
    if not path.is_file():
        raise HTTPException(404, "原始答卷图片暂不可用")
    return FileResponse(path, media_type="image/png", headers={
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


class ModelSettings(BaseModel):
    values: Dict[str, str] = Field(default_factory=dict)


class ModelCheck(ModelSettings):
    kind: Literal["llm", "vision"] = "llm"


def _require_config_admin(request):
    # Demo compatibility must never grant access to private service credentials.
    if require_admin(request).get("role") != "admin":
        raise HTTPException(403, "模型配置与连接检测需要已登录的管理员；演示模式请使用本地私密配置工具")


@router.post("/config/check")
async def tutor_config_check(req: ModelCheck, request: Request):
    _require_config_admin(request)
    from tutor.connection import check_connection
    try:
        return await asyncio.to_thread(check_connection, req.kind, req.values)
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@router.put("/config")
async def tutor_config(req: ModelSettings, request: Request):
    _require_config_admin(request)
    if any(key not in runtime.FIELDS or len(value) > 2000 for key, value in req.values.items()):
        raise HTTPException(422, "模型配置字段或长度无效")
    try:
        # Literal ASCII stars are not locally classified as invalid credentials.
        # Verify such changed keys before replacing any working configuration.
        from tutor.connection import check_connection
        for field, value in req.values.items():
            if field.endswith("API_KEY") and "*" in value:
                kind = "llm" if field.startswith("TUTOR_LLM") else "vision"
                result = await asyncio.to_thread(check_connection, kind, req.values)
                if not result["ok"]:
                    raise HTTPException(422, result["message"] + "；未保存新配置，原配置保持不变")
        await asyncio.to_thread(runtime.save_settings, req.values)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    return runtime.status()


@router.get("/sessions")
async def tutor_history(request: Request):
    claims = _identity(request)
    return {"sessions": await asyncio.to_thread(_sessions(request).list_for, claims["sub"])}


@router.get("/sessions/{session_id}")
async def tutor_session(session_id: str, request: Request):
    return _owned_session(request, session_id)


class FollowupReq(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    message_id: str = Field(min_length=1, max_length=80, pattern=r"^[a-zA-Z0-9_-]+$")


class PlaybackPosition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    step_index: int = Field(default=0, ge=0, le=1000, strict=True)
    sentence_index: int = Field(default=0, ge=0, le=10000, strict=True)
    spoken_chars: Optional[int] = Field(default=None, ge=0, le=20000, strict=True)


class StreamFollowupReq(FollowupReq):
    # The browser can send only position hints, not trusted grading/lesson text.
    model_config = ConfigDict(extra="forbid")
    playback: Optional[PlaybackPosition] = None
    intent: Literal["question", "continue"] = "question"


class CancelFollowupReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message_id: str = Field(min_length=1, max_length=80, pattern=r"^[a-zA-Z0-9_-]+$")


_stream_turns = {}
_stream_turns_lock = threading.RLock()
_interrupted_fragments = {}
_fragment_clock = time.monotonic
_FRAGMENT_TTL_SECONDS = 90
_FRAGMENT_MAX_CHARS = 2000
_FRAGMENT_MAX_ENTRIES = 64
_fragment_cleanup_timer = None


def _prune_interrupted_fragments():
    """Called under the turn lock: private temporary material never goes to disk."""
    now = _fragment_clock()
    for key, fragment in list(_interrupted_fragments.items()):
        if fragment["expires_at"] <= now or fragment["store_ref"]() is None:
            _interrupted_fragments.pop(key, None)


def _schedule_fragment_cleanup():
    """One bounded timer also removes expired snippets when nobody asks again."""
    global _fragment_cleanup_timer
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return  # Tests/internal synchronous calls still prune before any read.
    if _fragment_cleanup_timer:
        _fragment_cleanup_timer.cancel()
        _fragment_cleanup_timer = None
    if _interrupted_fragments:
        delay = max(0, min(item["expires_at"] for item in _interrupted_fragments.values()) - _fragment_clock())
        _fragment_cleanup_timer = loop.call_later(delay, _expire_interrupted_fragments)


def _expire_interrupted_fragments():
    with _stream_turns_lock:
        _prune_interrupted_fragments()
        _schedule_fragment_cleanup()


def _remember_interrupted_fragment(turn):
    _prune_interrupted_fragments()
    if not turn.public_partial.strip():
        return
    # Tail rather than head preserves the sentence the learner just interrupted.
    _interrupted_fragments[turn.key] = {"store_ref": weakref.ref(turn.store),
        "text": turn.public_partial[-_FRAGMENT_MAX_CHARS:],
        "expires_at": _fragment_clock() + _FRAGMENT_TTL_SECONDS}
    while len(_interrupted_fragments) > _FRAGMENT_MAX_ENTRIES:
        oldest = min(_interrupted_fragments, key=lambda key: _interrupted_fragments[key]["expires_at"])
        _interrupted_fragments.pop(oldest, None)
    _schedule_fragment_cleanup()


def _interrupted_fragment_for(store, session_id):
    # Route ownership is verified before reaching this private internal helper.
    with _stream_turns_lock:
        _prune_interrupted_fragments()
        fragment = _interrupted_fragments.get((id(store), session_id))
        if fragment and fragment["store_ref"]() is store:
            return fragment["text"]
        return None


class _StreamTurn:
    """One event-loop turn; the store's existing lock also guards legacy chat."""
    def __init__(self, store, session_id, message_id):
        self.store = store
        self.session_id = session_id
        self.message_id = message_id
        self.key = (id(store), session_id)
        self.task = None
        self.cancelled = False
        self.released = False
        self.completed = False
        self.public_partial = ""
        self.finished = asyncio.Event()

    def finish(self):
        with _stream_turns_lock:
            if self.released:
                return
            self.released = True
            if self.cancelled and not self.completed:
                _remember_interrupted_fragment(self)
            elif self.completed:
                _interrupted_fragments.pop(self.key, None)
            if _stream_turns.get(self.key) is self:
                _stream_turns.pop(self.key, None)
            self.store.end(self.session_id)
            self.finished.set()

    async def cancel(self):
        self.cancelled = True
        if self.task is None:
            self.finish()  # Response not started yet; no provider request to close.
            return
        if not self.task.done():
            self.task.cancel()
        try:
            await asyncio.wait_for(self.finished.wait(), timeout=1.5)
        except TimeoutError:
            # Fail closed: never free a lock while an old writer may still run.
            pass


class _TutorStreamingResponse(StreamingResponse):
    def __init__(self, content, turn):
        self.turn = turn
        super().__init__(content, media_type="text/event-stream", headers={
            "Cache-Control": "no-cache, no-store", "X-Accel-Buffering": "no"})

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            # Covers disconnect before the async generator was first advanced.
            try:
                await self.body_iterator.aclose()
            finally:
                self.turn.finish()


async def _begin_stream_turn(store, session_id, message_id):
    key = (id(store), session_id)
    with _stream_turns_lock:
        old = _stream_turns.get(key)
    if old:
        await old.cancel()
    with _stream_turns_lock:
        # A concurrent newer request may have won while cancellation awaited.
        if _stream_turns.get(key) is not None or not store.begin(session_id):
            raise HTTPException(409, "上一轮回答正在结束，请稍后重试")
        turn = _StreamTurn(store, session_id, message_id)
        _stream_turns[key] = turn
    return turn


@router.post("/sessions/{session_id}/messages/cancel")
async def tutor_cancel_followup(session_id: str, req: CancelFollowupReq, request: Request):
    _owned_session(request, session_id)  # Authorize before touching active turns.
    with _stream_turns_lock:
        turn = _stream_turns.get((id(_sessions(request)), session_id))
    cancelled = bool(turn and turn.message_id == req.message_id)
    if cancelled:
        await turn.cancel()
    return {"cancelled": cancelled, "message_id": req.message_id}


async def _followup_events(turn, item, req, llm, request):
    turn.task = asyncio.current_task()
    try:
        if turn.cancelled:
            return
        yield streaming.event("start", {"message_id": req.message_id})
        cached = next((message for message in item["messages"]
                       if message.get("message_id") == req.message_id and message.get("role") == "assistant"), None)
        if cached:
            turn.completed = True
            yield streaming.event("done", {"reply": cached, "session_id": turn.session_id,
                                            "evidence": item["context"]})
            return
        if len(item["messages"]) >= 80:
            yield streaming.event("error", {"code": "conversation_limit", "message": "本轮已达到 40 次追问，请开始新一轮讲解。"})
            return
        playback = req.playback.model_dump(exclude_none=True) if req.playback else None
        system, user = dialogue.followup_prompt(item["context"], item["messages"], req.text,
                                                item.get("script"), playback, req.intent,
                                                interrupted_fragment=_interrupted_fragment_for(turn.store, turn.session_id))
        parts = []
        source = "llm"
        try:
            async with aclosing(streaming.answer_chunks(llm, system, user)) as chunks:
                async for text in chunks:
                    if turn.cancelled or await request.is_disconnected():
                        return
                    parts.append(text)
                    # Only public answer deltas, already filtered by the adapter.
                    # This is temporary learning material, not completed history.
                    turn.public_partial = (turn.public_partial + text)[-_FRAGMENT_MAX_CHARS:]
                    yield streaming.event("delta", {"text": text})
        except streaming.TutorStreamError as exc:
            if parts:
                yield streaming.event("error", {"code": exc.code, "message": exc.message})
                return  # Partial reply must not be saved or declared complete.
            response = dialogue.offline_followup(item["context"], item["messages"], req.text,
                                                  item.get("script"), playback, req.intent)
            prefix = "讲解服务暂不可用，以下仅整理已保存依据。\n\n" if exc.code != "missing_config" else ""
            parts = [prefix + response["text"]]
            if len(parts[0]) > streaming.MAX_OUTPUT_CHARS:
                note = "\n（已有依据较长，已截取部分；完整内容请查看本题解析。）"
                parts[0] = parts[0][:streaming.MAX_OUTPUT_CHARS - len(note)] + note
            source = response["source"]
            turn.public_partial = parts[0][-_FRAGMENT_MAX_CHARS:]
            yield streaming.event("delta", {"text": parts[0]})
        text = "".join(parts).strip()
        if turn.cancelled or not text or await request.is_disconnected():
            return
        reply = {"role": "assistant", "text": text, "source": source, "message_id": req.message_id}
        item["messages"].extend([{"role": "user", "text": req.text, "message_id": req.message_id,
                                  "intent": req.intent}, reply])
        # Persist synchronously under the store's short local-file lock. There is
        # no await between the last cancellation check and commit, so an aborted
        # request cannot leave a background thread committing a partial turn.
        try:
            turn.store.save(item)
        except OSError:
            yield streaming.event("error", {"code": "history_unavailable",
                "message": "本次回答的历史记录未能保存，请稍后重试。"})
            return
        turn.completed = True
        yield streaming.event("done", {"reply": reply, "session_id": turn.session_id,
                                        "evidence": item["context"]})
    except asyncio.CancelledError:
        if not turn.cancelled:
            raise
        # An intentional interruption completes the empty tail normally instead
        # of making uvicorn log a failed ASGI request. Real disconnects propagate.
        return
    except Exception:
        # Unexpected transport/store failures must not expose an exception body
        # to the learner or accidentally convert partial output into a reply.
        yield streaming.event("error", {"code": "stream_error",
            "message": "本次实时讲解未完成，请稍后重试。"})
    finally:
        turn.finish()


@router.post("/sessions/{session_id}/messages/stream")
async def tutor_stream_followup(session_id: str, req: StreamFollowupReq, request: Request):
    if not req.text.strip():
        raise HTTPException(422, "请输入追问内容")
    _owned_session(request, session_id)  # HTTP auth/ownership errors before SSE.
    store = _sessions(request)
    turn = await _begin_stream_turn(store, session_id, req.message_id)
    try:
        item = store.get(session_id)
        return _TutorStreamingResponse(_followup_events(turn, item, req, _get_llm(request), request), turn)
    except BaseException:
        turn.finish()
        raise


@router.post("/sessions/{session_id}/messages")
async def tutor_followup(session_id: str, req: FollowupReq, request: Request):
    if not req.text.strip():
        raise HTTPException(422, "请输入追问内容")
    item = _owned_session(request, session_id)
    store = _sessions(request)
    if not store.begin(session_id):
        raise HTTPException(409, "老师正在回答上一条追问，请稍候")
    try:
        item = store.get(session_id)
        cached = next((m for m in item["messages"] if m.get("message_id") == req.message_id and m["role"] == "assistant"), None)
        if cached:
            return {"reply": cached, "session_id": session_id, "evidence": item["context"]}
        if len(item["messages"]) >= 80:
            raise HTTPException(409, "本轮对话已达到 40 次追问，请开始新一轮讲解")
        response = await asyncio.to_thread(dialogue.answer_followup, item["context"], item["messages"], req.text, _get_llm(request))
        reply = {"role": "assistant", "text": response["text"], "source": response["source"], "message_id": req.message_id}
        item["messages"].extend([{"role": "user", "text": req.text, "message_id": req.message_id}, reply])
        await asyncio.to_thread(store.save, item)
        return {"reply": reply, "session_id": session_id, "evidence": item["context"]}
    finally:
        store.end(session_id)


@router.get("/kp/{kp_id}")
async def tutor_kp_script(kp_id: int):
    """获取某知识点的预置讲解素材 + 例题。"""
    script = explainer.get_preset_script(kp_id)
    if not script:
        raise HTTPException(status_code=404, detail=f"知识点 {kp_id} 无预置讲稿")
    exercises = exercise.get_exercises(kp_id, count=2)
    return {"script": script, "exercises": exercises}


# ==================== 数字人视频（P1） ====================

class VideoReq(BaseModel):
    script_steps: List[Dict[str, Any]]
    kp_ids: List[int] = []
    style: str = "default"
    provider_name: Optional[str] = None


@router.post("/video")
async def tutor_video_generate(req: VideoReq):
    """提交数字人讲解视频生成任务（异步）。"""
    if not req.script_steps:
        raise HTTPException(status_code=400, detail="script_steps 不能为空")
    job = video_jobs.submit_video_job(
        script_steps=req.script_steps,
        kp_ids=req.kp_ids,
        style=req.style,
        provider_name=req.provider_name,
    )
    _tutor_stats["video_requested"] += 1
    return {"job_id": job["job_id"], "status": job["status"], "provider": job["provider"]}


@router.get("/video/providers")
async def tutor_video_providers():
    """列出可用的数字人视频 Provider。"""
    return {"providers": video_jobs.get_available_providers()}


@router.get("/video/{job_id}")
async def tutor_video_status(job_id: str):
    """查询视频生成任务状态（轮询用）。"""
    job = video_jobs.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"任务不存在: {job_id}")
    return {
        "job_id": job["job_id"],
        "status": job["status"],
        "progress": job["progress"],
        "video_url": job["video_url"],
        "error": job["error"],
        "provider": job["provider"],
    }


@router.get("/video-file/{filename}")
async def tutor_video_file(filename: str):
    """提供生成的视频/字幕文件下载与播放。"""
    # 安全校验：只允许字母数字和 .-_
    import re
    if not re.match(r'^[a-zA-Z0-9._-]+$', filename):
        raise HTTPException(status_code=400, detail="非法文件名")
    video_dir = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        "data", "tutor_videos",
    )
    path = os.path.join(video_dir, filename)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="文件不存在")
    return FileResponse(path)


@router.get("/stats")
async def tutor_stats():
    """AI 讲解子系统使用统计（讲解次数 / 练习正确率 / 视频生成 / 知识点分布）。"""
    jobs = video_jobs.list_jobs()
    video_done = sum(1 for j in jobs if j["status"] == "done")
    attempted = _tutor_stats["exercise_attempted"]
    correct = _tutor_stats["exercise_correct"]
    accuracy = round(correct / attempted, 3) if attempted > 0 else 0.0
    # 按讲解次数降序排列知识点分布
    by_kp_sorted = sorted(
        _tutor_stats["by_kp"].items(), key=lambda x: -x[1]
    )
    return {
        "explanation_count": _tutor_stats["explanation_count"],
        "exercise_attempted": attempted,
        "exercise_correct": correct,
        "exercise_accuracy": accuracy,
        "video_requested": _tutor_stats["video_requested"],
        "video_done": video_done,
        "top_kp": [{"kp_id": int(k), "count": v} for k, v in by_kp_sorted[:10]],
    }


# ==================== 本机实时数字人（与既有讲解会话绑定） ====================

class LocalAvatarConnectReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tutor_session_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    sdp: str = Field(min_length=5, max_length=65536, pattern=r"^v=0")
    type: Literal["offer"] = "offer"


class LocalAvatarPrepareReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=4000)
    utterance_id: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    generation: int = Field(ge=0, le=1000000, strict=True)


class LocalAvatarSpeakReq(LocalAvatarPrepareReq):
    gesture: Optional[Literal["neutral", "explain", "question", "enumerate", "emphasize",
                              "point_left", "compare", "summary", "listen"]] = None


class LocalAvatarInterruptReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    generation: int = Field(ge=0, le=1000000, strict=True)


def _avatar_bridge(request):
    from tutor.local_avatar import bridge
    return getattr(request.app.state, "local_avatar_bridge", bridge)


def _avatar_owned(request, avatar_session_id):
    from tutor.local_avatar import AvatarError
    claims = _identity(request)
    try:
        binding = _avatar_bridge(request).lookup(avatar_session_id)
    except AvatarError as error:
        raise HTTPException(error.status, error.message) from None
    # Recheck durable lesson ownership and current class approval on every call,
    # not merely when the video connection was initially established.
    _owned_session(request, binding.tutor_session_id)
    if binding.owner != str(claims["sub"]) and claims.get("role") != "admin":
        raise HTTPException(403, "只能控制自己的数字人课堂")
    return binding


async def _avatar_result(operation):
    from tutor.local_avatar import AvatarError
    try:
        return await operation
    except AvatarError as error:
        raise HTTPException(error.status, error.message) from None


@router.get("/avatar/capabilities")
async def tutor_avatar_capabilities(request: Request):
    _identity(request)
    return await _avatar_result(_avatar_bridge(request).capabilities())


@router.post("/avatar/connect")
async def tutor_avatar_connect(req: LocalAvatarConnectReq, request: Request):
    claims = _identity(request)
    _owned_session(request, req.tutor_session_id)
    return await _avatar_result(_avatar_bridge(request).connect(
        str(claims["sub"]), req.tutor_session_id, req.sdp))


@router.post("/avatar/{avatar_session_id}/speak")
async def tutor_avatar_speak(avatar_session_id: str, req: LocalAvatarSpeakReq, request: Request):
    binding = _avatar_owned(request, avatar_session_id)
    if not req.text.strip():
        raise HTTPException(422, "讲解正文不能为空")
    return await _avatar_result(_avatar_bridge(request).speak(
        binding, req.text, req.utterance_id, req.generation, req.gesture))


@router.post("/avatar/{avatar_session_id}/prepare")
async def tutor_avatar_prepare(avatar_session_id: str, req: LocalAvatarPrepareReq, request: Request):
    binding = _avatar_owned(request, avatar_session_id)
    if not req.text.strip():
        raise HTTPException(422, "讲解正文不能为空")
    return await _avatar_result(_avatar_bridge(request).prepare(
        binding, req.text, req.utterance_id, req.generation))


@router.post("/avatar/{avatar_session_id}/interrupt")
async def tutor_avatar_interrupt(avatar_session_id: str, req: LocalAvatarInterruptReq, request: Request):
    binding = _avatar_owned(request, avatar_session_id)
    return await _avatar_result(_avatar_bridge(request).interrupt(binding, req.generation))


@router.get("/avatar/{avatar_session_id}/status")
async def tutor_avatar_status(avatar_session_id: str, request: Request):
    binding = _avatar_owned(request, avatar_session_id)
    return await _avatar_result(_avatar_bridge(request).status(binding))


@router.post("/avatar/{avatar_session_id}/close")
async def tutor_avatar_close(avatar_session_id: str, request: Request):
    binding = _avatar_owned(request, avatar_session_id)
    return await _avatar_result(_avatar_bridge(request).close(binding))
