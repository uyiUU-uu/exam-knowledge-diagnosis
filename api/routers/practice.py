"""可作答的练习供给、难度阶梯与按范围限定的推荐。"""
import copy
import math
import random
from contextlib import nullcontext
from typing import List, Literal, Optional, Union

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from api.security import require_authenticated, require_student_or_teacher
from api.routers.diagnosis import consistent_diagnosis
from api.routers.exam import _require_student_session_access, _session_mastery
from utils import exposure_log, recommender
from utils.diagnosis_state import internal_student_id, model_metadata
from utils.error_patterns import ladder_status
from utils.item_master import ItemMasterError, make_key, require_practice_key
from utils.question_bank import QUESTIONS
from utils.student_id import parse_student_id, resolve_raw_student_id

router = APIRouter(prefix="/api", tags=["Practice"])
_PRIVATE_FIELDS = {"answer", "reference_answer", "analysis", "equivalents", "key_points", "test_cases"}


def _public_question(question):
    result = {key: copy.deepcopy(value) for key, value in question.items() if key not in _PRIVATE_FIELDS}
    if result.get("id"):
        result["item_key"] = make_key("practice", result["id"])
    return result


@router.get("/questions")
def questions(request: Request, kp_id: Optional[int] = Query(None, ge=1),
              difficulty: Optional[Literal["入门", "进阶", "挑战"]] = None,
              limit: int = Query(10, ge=1, le=100)):
    require_authenticated(request)
    kg = request.app.state.kg
    if kp_id is not None and kp_id not in kg.nodes:
        raise HTTPException(404, "知识点不存在")
    pool = [question for question in QUESTIONS if question["kp_id"] in kg.nodes
            and (kp_id is None or question["kp_id"] == kp_id)
            and (difficulty is None or question["difficulty"] == difficulty)]
    items = []
    for question in random.sample(pool, min(limit, len(pool))):
        item = _public_question(question)
        item["kp_name"] = kg.get_kp_name(item["kp_id"])
        items.append(item)
    return {"questions": items, "count": len(items)}


@router.get("/questions/all")
def all_questions(request: Request):
    """题库全量列表（不含答案），供教师布置作业时挑选题目。"""
    require_authenticated(request)
    kg = request.app.state.kg
    items = []
    for question in QUESTIONS:
        if question["kp_id"] not in kg.nodes:
            continue
        item = _public_question(question)
        item["kp_name"] = kg.get_kp_name(item["kp_id"])
        items.append(item)
    return {"questions": items, "total": len(items)}


@router.get("/ladder")
def ladders(request: Request):
    require_authenticated(request)
    kg = request.app.state.kg
    detail = [{"kp_id": kp, "kp_name": kg.get_kp_name(kp), **ladder_status(kp)}
              for kp in sorted(kg.nodes)]
    return {"detail": detail, "total": sum(item["total"] for item in detail),
            "complete_count": sum(item["complete"] for item in detail)}


def _practice_history(request):
    tracker = request.app.state.tracker
    lock = getattr(tracker, "_lock", None)
    with lock if lock is not None else nullcontext():
        return copy.deepcopy(tracker.data.get("records", []))


@router.get("/recommend/practice/{student_id}")
@consistent_diagnosis
def recommend_practice(request: Request, student_id: str, limit: int = Query(10, ge=1, le=50),
                       session_id: Optional[str] = Query(None, min_length=1, max_length=160)):
    require_student_or_teacher(request, student_id)
    sid = parse_student_id(student_id)
    kg = request.app.state.kg
    mastery = None
    pending = 0
    source, label = "generic_prior", "通用题库先验（暂无个人诊断证据）"
    if session_id is not None:
        _session, entry, _claims = _require_student_session_access(request, session_id, student_id)
        mastery = _session_mastery(entry)
        pending = len(entry.get("needs_review") or [])
        source, label = "session_grade_and_practice", "本次考试与练习证据"
        if pending:
            label = "本次已判题与练习证据（仍有题目待复核）"
        if not mastery:
            source, label = "session_generic_prior", "本次考试尚无可判分证据，按通用题库先验推荐"
    elif getattr(request.app.state, "model_ready", False):
        processor = request.app.state.data_processor
        if resolve_raw_student_id(student_id, processor) is not None:
            internal = internal_student_id(request, student_id)
            kp_ids = kg.get_all_kp_ids()
            values = request.app.state.model.get_student_mastery(internal, kp_ids, request.app.state.device)
            mastery = dict(zip(kp_ids, (float(value) for value in values)))
            source, label = "diagnosis_model", "已训练的历史诊断模型"
    if mastery:
        mastery = {kp: value for kp, value in mastery.items() if math.isfinite(value) and 0 <= value <= 1}
    profile = recommender.student_profile(sid, records=_practice_history(request),
                                         exposed_keys=exposure_log.exposure_counts(sid))
    result = recommender.recommend(sid, mastery, kg, limit=limit, profile=profile)
    result["items"] = [_public_question(item) for item in result["items"]]
    result.update({"session_id": session_id, "mastery_source": source, "mastery_source_label": label,
                   "pending_review": pending, "model_metadata": model_metadata(request)})
    try:
        event = exposure_log.log_exposure(sid, "practice", result["policy"],
                                          [item["item_key"] for item in result["items"]], session_id=session_id)
        result["exposure_logged"] = bool(event.get("written"))
    except OSError:
        result["exposure_logged"] = False
    return result


class ExposureRequest(BaseModel):
    student_id: Union[str, int]
    scene: Literal["practice", "practice_click", "prescription", "prescription_click", "homework"] = "practice"
    policy: Optional[str] = Field(None, max_length=100)
    items: List[str] = Field(min_length=1, max_length=100)


@router.post("/exposure")
def record_exposure(request: Request, body: ExposureRequest):
    require_student_or_teacher(request, body.student_id)
    sid = parse_student_id(body.student_id)
    keys = []
    for item in body.items:
        try:
            key, _entry = require_practice_key(item)
        except ItemMasterError as error:
            raise HTTPException(422, "曝光记录必须指向可作答的练习题") from error
        keys.append(key)
    return exposure_log.log_exposure(sid, body.scene, body.policy or "manual", keys)
