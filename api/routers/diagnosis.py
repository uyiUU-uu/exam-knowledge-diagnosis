"""
诊断/推荐/处方路由：
- /api/mastery/{sid}
- /api/class-stats
- /api/recommend/{sid}
- /api/root-cause/{sid}
- /api/learning-path/{sid}
- /api/prescription/{sid}
- /api/profile/{sid}
- /api/explain/{sid}/{kp_id}
- /api/data-quality
- /api/progress-delta/{sid}
- /api/report/{sid}
- /api/students
- /api/progress/{sid}
- /api/wrongbook/{sid}
"""

from typing import Optional, List, Dict, Any
from fastapi import APIRouter, Depends, Path, HTTPException, Request
from pydantic import BaseModel
import numpy as np
from contextlib import nullcontext
from datetime import datetime, timezone

router = APIRouter(prefix="/api", tags=["Diagnosis & Recommendation"])


# 依赖：从 app.state 获取共享状态
def get_kg(request: Request):
    return request.app.state.kg


def get_model(request: Request):
    require_ready(request)
    return request.app.state.model


def get_data_processor(request: Request):
    return request.app.state.data_processor


def get_device(request: Request):
    return request.app.state.device


# 依赖：学号解析
from utils.student_id import resolve_sid
from api.security import (require_authenticated, require_student_or_teacher, require_teacher,
                          owns_active_dataset, same_student_id)
from utils.remediation_tasks import tasks
from utils.diagnosis_state import model_metadata, require_ready, internal_student_id


def consistent_diagnosis(func):
    from functools import wraps
    from inspect import signature
    from contextlib import nullcontext
    parameters = signature(func)
    @wraps(func)
    def guarded(*args, **kwargs):
        request = parameters.bind_partial(*args, **kwargs).arguments.get('request')
        lock = getattr(request.app.state, '_train_lock', None) if request is not None else None
        with lock if lock is not None else nullcontext():
            return func(*args, **kwargs)
    return guarded


# ==================== 缓存辅助 ====================
_student_cache = {"dp": None, "sig": None, "val": None}
_class_mastery_cache = {"model": None, "dp": None, "sig": None, "val": None}


def _build_student_list(request) -> List[Dict]:
    """学生列表：一次分组聚合，带缓存"""
    dp = get_data_processor(request)
    sig = (len(dp.records), len(dp.student_map), getattr(request.app.state, '_data_mutation_revision', 0))
    if _student_cache["dp"] is dp and _student_cache["sig"] == sig:
        return _student_cache["val"]

    buckets: Dict[int, List[int]] = {}
    for r in dp.records:
        b = buckets.setdefault(r.student_id, [0, 0])
        b[0] += int(r.correct)
        b[1] += 1

    students = []
    for raw_id, internal_id in dp.student_map.items():
        c, t = buckets.get(internal_id, (0, 0))
        students.append({
            "student_id": raw_id,
            "internal_id": internal_id,
            "student_name": raw_id,
            "total_questions": t,
            "correct_count": c,
            "accuracy": round(c / t, 4) if t > 0 else 0
        })
    _student_cache.update({"dp": dp, "sig": sig, "val": students})
    return students


def _percentile(student_m: float, class_list: List[float]) -> float:
    """学生在班级中的百分位 = 掌握度低于他的人数占比"""
    if not class_list:
        return 0.0
    below = sum(1 for x in class_list if x < student_m)
    return below / len(class_list)


def _get_mastery_map(request, student_id: int) -> Dict[int, float]:
    """获取指定学生的知识点掌握度映射 {kp_id: mastery}"""
    model = get_model(request)
    kg = get_kg(request)
    device = get_device(request)
    all_kp_ids = kg.get_all_kp_ids()
    mastery = model.get_student_mastery(internal_student_id(request, student_id), all_kp_ids, device)
    return {int(all_kp_ids[i]): float(mastery[i]) for i in range(len(all_kp_ids))}


# ==================== 辅助函数 ====================
def _build_radar_data(details: List[Dict]) -> Dict:
    """构建雷达图数据"""
    chapters = {}
    for d in details:
        ch = d["chapter"]
        if ch not in chapters:
            chapters[ch] = []
        chapters[ch].append(d["mastery"])
    return {
        "labels": list(chapters.keys()),
        "values": [round(float(np.mean(v)), 4) for v in chapters.values()]
    }


def _build_heatmap_data(details: List[Dict]) -> Dict:
    """构建热力图数据"""
    return {
        "nodes": [{"id": d["kp_id"], "name": d["kp_name"],
                    "value": d["mastery"], "chapter": d["chapter"]}
                  for d in details]
    }


# ==================== 路由 ====================

@router.get("/students")
def get_students(request: Request):
    """获取名单内全部学生，并标注账号是否已注册、是否待审核"""
    require_teacher(request)
    dp = get_data_processor(request)
    if dp and len(dp.records) > 0:
        students = _roster_rows(request)
        return {"students": students, "total": len(students)}
    else:
        return {"students": [], "total": 0, "message": "请先上传成绩数据"}


@router.get("/mastery/{student_id}")
@consistent_diagnosis
def get_mastery(request: Request, student_id: int = Depends(resolve_sid)):
    require_student_or_teacher(request, student_id)
    """获取指定学生的知识掌握度"""
    kg = get_kg(request)
    model = get_model(request)
    device = get_device(request)

    all_kp_ids = kg.get_all_kp_ids()
    try:
        mastery = model.get_student_mastery(internal_student_id(request, student_id), all_kp_ids, device)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=503,
                            detail=f"模型重建中，请稍后刷新（{e}）")

    # 组织返回数据
    details = []
    for i, kp_id in enumerate(all_kp_ids):
        kp = kg.nodes[kp_id]
        mastery_val = float(mastery[i])
        details.append({
            "kp_id": kp_id,
            "kp_name": kp.name,
            "chapter": kp.chapter,
            "mastery": round(mastery_val, 4),
            "status": "掌握" if mastery_val > 0.6 else ("薄弱" if mastery_val < 0.4 else "一般"),
            "difficulty": kp.difficulty
        })

    # 按掌握度排序
    details.sort(key=lambda x: x["mastery"], reverse=True)

    # 统计
    strong = sum(1 for d in details if d["mastery"] > 0.6)
    weak = sum(1 for d in details if d["mastery"] < 0.4)
    medium = len(details) - strong - weak

    return {
        "student_id": student_id,
        "total_kp": len(all_kp_ids),
        "strong_count": strong,
        "weak_count": weak,
        "medium_count": medium,
        "average_mastery": round(float(np.mean(mastery)), 4),
        "details": details,
        "radar_data": _build_radar_data(details),
        "heatmap_data": _build_heatmap_data(details),
        "model_metadata": model_metadata(request),
    }


@router.get("/class-stats")
@consistent_diagnosis
def get_class_stats(request: Request):
    """获取班级整体统计"""
    require_teacher(request)
    require_ready(request)
    dp = request.app.state.data_processor
    kg = get_kg(request)

    if not dp or len(dp.records) == 0:
        return {"message": "请先上传成绩数据"}

    all_kp_ids = kg.get_all_kp_ids()
    visible = _roster_rows(request)
    # 名单以数据集为准；注册/审核只作标注，不改变名单人数。
    registered_count = sum(1 for row in visible if row['registered'])
    pending_count = sum(1 for row in visible if row['approval_status'] == 'pending')
    embedding = getattr(request.app.state.model, 'student_embedding', None)
    ready_students = [row for row in visible if embedding is None or row['internal_id'] < embedding.num_embeddings]
    pending_students = [row['student_name'] for row in visible if row not in ready_students]
    all_student_ids = [row['internal_id'] for row in ready_students]
    if not all_student_ids:
        return {"total_students": len(visible), "registered_count": registered_count,
                "pending_count": pending_count, "message": "暂无学生数据，请先上传成绩单"}

    # 复用班级掌握度矩阵
    matrix = _get_class_mastery_matrix(request, all_kp_ids)
    kp_avg = np.array([float(np.mean(matrix[k])) if matrix[k] else 0.0 for k in all_kp_ids])

    # 按章节聚合
    chapter_stats = {}
    for i, kp_id in enumerate(all_kp_ids):
        ch = kg.nodes[kp_id].chapter
        if ch not in chapter_stats:
            chapter_stats[ch] = []
        chapter_stats[ch].append({
            "kp_id": kp_id,
            "kp_name": kg.get_kp_name(kp_id),
            "avg_mastery": round(float(kp_avg[i]), 4),
            "mastery_level": "掌握" if kp_avg[i] > 0.6 else ("薄弱" if kp_avg[i] < 0.4 else "一般")
        })

    # 找出班级最薄弱的知识点
    weakest = []
    for i, kp_id in enumerate(all_kp_ids):
        weakest.append({
            "kp_id": kp_id,
            "kp_name": kg.get_kp_name(kp_id),
            "chapter": kg.nodes[kp_id].chapter,
            "avg_mastery": round(float(kp_avg[i]), 4)
        })
    weakest.sort(key=lambda x: x["avg_mastery"])

    return {
        "total_students": len(visible),
        "registered_count": registered_count,
        "pending_count": pending_count,
        "pending_student_ids": pending_students,
        "total_kp": len(all_kp_ids),
        "class_avg_mastery": round(float(np.mean(kp_avg)), 4),
        "chapter_stats": chapter_stats,
        "weakest_kps": weakest[:5],
        "strongest_kps": weakest[-5:][::-1],
    }


@router.get("/class-report")
@consistent_diagnosis
def get_class_report(request: Request):
    """教学报告：班级掌握度、练习量、共性错题与教学重点建议。"""
    require_teacher(request)
    require_ready(request)
    kg = get_kg(request)
    visible = _visible_students(request)
    if not visible:
        return {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"), "total_students": 0,
                "class_avg_mastery": 0.0, "total_practice": 0, "active_students": 0,
                "weak_kps": [], "common_wrong": [], "suggestions": [],
                "message": "当前班级还没有已审核的学生，邀请学生用学号注册并通过审核后即可生成报告。"}

    all_kp_ids = kg.get_all_kp_ids()
    matrix = _get_class_mastery_matrix(request, all_kp_ids)
    embedding = getattr(request.app.state.model, 'student_embedding', None)
    ready_students = [row for row in visible if embedding is None or row['internal_id'] < embedding.num_embeddings]
    kp_avg = {kp_id: (float(np.mean(matrix[kp_id])) if matrix[kp_id] else 0.0) for kp_id in all_kp_ids}
    weakest = sorted(
        ({"kp_id": kp_id, "kp_name": kg.get_kp_name(kp_id),
          "chapter": kg.nodes[kp_id].chapter, "avg_mastery": round(kp_avg[kp_id], 4)}
         for kp_id in all_kp_ids),
        key=lambda item: item["avg_mastery"])

    # 练习记录（只统计当前教师可见的学生，且以每题最近一次作答为当前状态）
    tracker_store = getattr(request.app.state, "tracker", tracker)
    lock = getattr(tracker_store, "_lock", None)
    with lock if lock is not None else nullcontext():
        records = [dict(record) for record in tracker_store.data.get("records", [])]
    visible_ids = {row["internal_id"] for row in ready_students}
    scoped = [record for record in records if record["student_id"] in visible_ids]
    latest = {(record["student_id"], record["question_id"]): record for record in scoped}

    from collections import Counter
    from utils.question_bank import get_question_by_id
    wrong_counter = Counter(record["question_id"] for record in latest.values() if not record["correct"])
    common_wrong = []
    for question_id, wrong_count in wrong_counter.most_common(5):
        question = get_question_by_id(question_id)
        if not question:
            continue
        common_wrong.append({
            "question_id": question_id,
            "wrong_count": wrong_count,
            "stem": question.get("stem", ""),
            "difficulty": question.get("difficulty", ""),
            "error_pattern": question.get("error_pattern") or "高频错题",
            "kp_name": kg.get_kp_name(question["kp_id"]) if question.get("kp_id") in kg.nodes else "未关联知识点",
        })

    suggestions = [{
        "kp_id": item["kp_id"],
        "kp_name": item["kp_name"],
        "chapter": item["chapter"],
        "avg_mastery": item["avg_mastery"],
        "text": (f"班级平均掌握度仅 {round(item['avg_mastery'] * 100)}%，"
                 f"建议先用一节课复核「{item['kp_name']}」的核心概念，再布置配套练习并安排复测。"),
    } for item in weakest[:3]]

    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "total_students": len(ready_students),
        "class_avg_mastery": round(float(np.mean(list(kp_avg.values()))) if kp_avg else 0.0, 4),
        "total_practice": len(scoped),
        "active_students": len({record["student_id"] for record in scoped}),
        "weak_kps": weakest[:5],
        "common_wrong": common_wrong,
        "suggestions": suggestions,
    }


@router.get("/recommend/{student_id}")
@consistent_diagnosis
def get_recommendation(student_id: int = Depends(resolve_sid), request: Request = None):
    """获取个性化复习推荐"""
    require_student_or_teacher(request, student_id)
    kg = get_kg(request)
    model = get_model(request)
    device = get_device(request)

    all_kp_ids = kg.get_all_kp_ids()
    mastery = model.get_student_mastery(internal_student_id(request, student_id), all_kp_ids, device)

    # 找薄弱知识点
    weak_kps = []
    for i, kp_id in enumerate(all_kp_ids):
        m = float(mastery[i])
        if m < 0.4:
            weak_kps.append({
                "kp_id": kp_id,
                "kp_name": kg.get_kp_name(kp_id),
                "chapter": kg.nodes[kp_id].chapter,
                "mastery": round(m, 4),
                "priority": "高" if m < 0.2 else "中"
            })

    weak_kps.sort(key=lambda x: x["mastery"])

    # 根据知识点关联，推荐先学的前置知识点
    recommendations = []
    for wkp in weak_kps[:5]:
        related = kg.get_related_knowledge_points(wkp["kp_id"], top_k=3)
        prereqs = kg.nodes[wkp["kp_id"]].prerequisites
        recommendations.append({
            "weak_kp": wkp,
            "prerequisites": [{
                "kp_id": p,
                "kp_name": kg.get_kp_name(p),
                "mastery": round(float(mastery[all_kp_ids.index(p)]), 4) if p in all_kp_ids else None
            } for p in prereqs],
            "related_kps": [{
                "kp_id": r_id,
                "kp_name": kg.get_kp_name(r_id),
                "relation_weight": round(r_weight, 4)
            } for r_id, r_weight in related],
            "suggestion": f"建议先复习{'、'.join(kg.get_kp_name(p) for p in prereqs)}，再攻破{wkp['kp_name']}" if prereqs else f"建议重点练习{wkp['kp_name']}相关题目"
        })

    return {
        "student_id": student_id,
        "weak_kp_count": len(weak_kps),
        "recommendations": recommendations,
    }


@router.get("/root-cause/{student_id}")
@consistent_diagnosis
def get_root_cause(student_id: int = Depends(resolve_sid), request: Request = None):
    """薄弱根因溯源：定位传导链最上游的薄弱知识点"""
    require_student_or_teacher(request, student_id)
    kg = get_kg(request)
    mastery_map = _get_mastery_map(request, student_id)
    from utils.analysis import build_root_cause_analysis
    analysis = build_root_cause_analysis(kg, mastery_map)
    return {"student_id": student_id, **analysis}


@router.get("/learning-path/{student_id}")
@consistent_diagnosis
def get_learning_path(student_id: int = Depends(resolve_sid), request: Request = None):
    """个性化学习路径：薄弱点按前置依赖拓扑排序，生成复习路径"""
    require_student_or_teacher(request, student_id)
    kg = get_kg(request)
    mastery_map = _get_mastery_map(request, student_id)
    from utils.analysis import build_learning_path
    path_data = build_learning_path(kg, mastery_map)
    return {"student_id": student_id, **path_data}


# ==================== 处方 ====================

def _stage_days(stage_no: int, total: int) -> str:
    if total <= 1:
        return "第 1 天"
    if stage_no == 1:
        return "第 1–2 天"
    if stage_no == total:
        return f"第 {total} 天"
    return f"第 {stage_no} 天"


_STAGE_GOALS = {
    "first": "口诀能背出来，入门档的题一次做对。",
    "middle": "进阶档的题能独立做对，不看解析。",
    "last": "能独立写出一段完整代码，把前面学的连起来用。",
}


def _stage_title(stage_no: int, total: int) -> str:
    if stage_no == 1:
        return "先补地基"
    if stage_no == total:
        return "串起来用"
    return "主攻薄弱"


def _visible_students(request):
    """当前账号可见的学生名单。

    管理员与「导入并发布了当前数据集」的教师看全量名单（学生是否注册不影响）；
    其他教师按班级成员判断；学生只能看到本人。
    """
    claims = require_authenticated(request)
    role = claims.get('role')
    rows = _build_student_list(request)
    if role in {'admin', 'demo'}:
        return rows
    if role == 'teacher':
        teacher_id = str(claims.get('sub') or '')
        if owns_active_dataset(request, teacher_id):
            return rows
        from api.routers.auth import teacher_can_access_student
        return [row for row in rows if teacher_can_access_student(teacher_id, row['student_name'])]
    return [row for row in rows if same_student_id(claims.get('sub'), row['student_name'])]


def _roster_rows(request):
    """名单行附加账号注册状态，前端据此区分「未注册」与「待审核」。"""
    from api.routers.auth import account_for_student, student_accounts
    accounts = student_accounts()
    rows = []
    for row in _visible_students(request):
        account = account_for_student(accounts, row['student_name']) or {}
        rows.append({**row,
                     'registered': bool(account),
                     'approval_status': account.get('approval_status'),
                     'class_name': account.get('class_name')})
    return rows


def _get_class_mastery_matrix(request, all_kp_ids):
    """班级掌握度矩阵"""
    dp = request.app.state.data_processor
    require_ready(request)
    embedding = getattr(request.app.state.model, 'student_embedding', None)
    student_ids = [row['internal_id'] for row in _visible_students(request)
                   if embedding is None or row['internal_id'] < embedding.num_embeddings]
    sig = (len(dp.records), tuple(student_ids), tuple(all_kp_ids), getattr(request.app.state, '_data_mutation_revision', 0))
    if (_class_mastery_cache["model"] is request.app.state.model and _class_mastery_cache["dp"] is dp
            and _class_mastery_cache["sig"] == sig):
        return _class_mastery_cache["val"]

    model = request.app.state.model
    device = request.app.state.device
    matrix = {kp_id: [] for kp_id in all_kp_ids}
    for sid in student_ids:
        m = model.get_student_mastery(sid, all_kp_ids, device)
        for i, kp_id in enumerate(all_kp_ids):
            matrix[kp_id].append(float(m[i]))
    _class_mastery_cache.update({"model": request.app.state.model, "dp": dp, "sig": sig, "val": matrix})
    return matrix


def _build_stages(path, kg) -> List[Dict]:
    """把学习路径按 layer 分组成阶段，每阶段附具体错因与可作答的练习题"""
    from utils.error_patterns import get_error_patterns_resolved

    if not path:
        return []
    total_stages = max(p["layer"] for p in path) + 1
    stages = []
    for layer in range(total_stages):
        items = [p for p in path if p["layer"] == layer]
        stage_kps = {it["kp_id"] for it in items}
        later = [p for p in path if p["layer"] > layer]
        driven = sum(1 for p in later
                     if any(pr in stage_kps for pr in kg.nodes[p["kp_id"]].prerequisites))
        enriched = []
        for it in items:
            pat = get_error_patterns_resolved(it["kp_id"], limit=3)
            drives = sum(1 for p in later
                         if it["kp_id"] in kg.nodes[p["kp_id"]].prerequisites)
            enriched.append({
                "kp_id": it["kp_id"],
                "kp_name": it["kp_name"],
                "mastery": it["mastery"],
                "role": it["role"],
                "drives": drives,
                "errors": pat["errors"],
                "practices": pat["practices"],
                "practice_questions": pat["practice_questions"],
                "ladder": pat["ladder"],
                "kit": pat.get("kit"),
            })
        stages.append({
            "stage": layer + 1,
            "days": _stage_days(layer + 1, total_stages),
            "title": _stage_title(layer + 1, total_stages),
            "why": _stage_why(layer + 1, total_stages, len(items), driven),
            "goal": _stage_goal(layer + 1, total_stages),
            "items": enriched,
        })
    return stages


def _stage_why(stage_no: int, total: int, n_items: int, n_driven: int) -> str:
    if stage_no == 1:
        base = f"这 {n_items} 个点处在最上游，是后面知识点的前置"
        return (base + f"，与后面 {n_driven} 个薄弱点有关联；建议先核查并用新题复测。" if n_driven > 0
                else base + "。")
    if stage_no == total:
        return (f"完成前面的学习与复测后，最后这 {n_items} 个点练的是"
                "「把学过的连起来写成一段代码」。")
    if n_driven > 0:
        return (f"这一阶段练习 {n_items} 个薄弱点；"
                f"它们又是后面 {n_driven} 个点的前置。")
    return f"这一阶段练习 {n_items} 个薄弱点，并检查前置知识是否掌握。"


def _stage_goal(stage_no: int, total: int) -> str:
    if stage_no == 1:
        return _STAGE_GOALS["first"]
    if stage_no == total:
        return _STAGE_GOALS["last"]
    return _STAGE_GOALS["middle"]


def _latest_student_exam(request: Request, student_id):
    """先解析已保存的学号别名，再只使用该学生最近一次报告的证据。"""
    from api.security import same_student_id
    from utils.student_id import resolve_raw_student_id

    store = getattr(request.app.state, "grade_store", None)
    if store is None:
        return None
    candidates = []
    if hasattr(store, "list_all"):
        # 两种 JSON / PostgreSQL 存储共用同一套已保存报告键映射。
        # 仅会话级索引会漏掉历史报告，因此还要检查已保存的别名。
        for saved_sid, entries in store.list_all().items():
            if same_student_id(saved_sid, student_id):
                candidates.extend((saved_sid, entry) for entry in entries)
    else:
        raw_sid = resolve_raw_student_id(student_id, get_data_processor(request))
        for saved_sid in dict.fromkeys([raw_sid, str(student_id)]):
            if saved_sid is None:
                continue
            entry = store.get_exam(saved_sid)
            if entry:
                candidates.append((saved_sid, entry))

    owned = []
    for saved_sid, entry in candidates:
        owner = entry.get("student_id", saved_sid)
        if not same_student_id(owner, student_id):
            continue
        require_student_or_teacher(request, owner)
        owned.append(entry)

    def saved_at(entry):
        try:
            timestamp = datetime.fromisoformat(str(entry.get("timestamp", "")))
            return timestamp.replace(tzinfo=timezone.utc).timestamp() if timestamp.tzinfo is None else timestamp.timestamp()
        except (ValueError, OverflowError, OSError):
            return float("-inf")

    # 已保存列表按从旧到新排列；并列时保持「最后保存生效」。
    return max(reversed(owned), key=saved_at, default=None)


@router.get("/prescription/{student_id}")
@consistent_diagnosis
def get_prescription(request: Request, student_id: int = Depends(resolve_sid)):
    require_student_or_teacher(request, student_id)
    """生成「处方」：诊断 Dx + 分阶段处方 R + 复诊 + 同伴对比"""
    dp = request.app.state.data_processor
    kg = get_kg(request)

    if not dp or len(dp.records) == 0:
        raise HTTPException(status_code=400, detail="暂无成绩数据，请先上传成绩单")

    all_kp_ids = kg.get_all_kp_ids()
    mastery_map = _get_mastery_map(request, student_id)

    # 诊断快照留档
    request.app.state.tracker.add_snapshot(student_id, mastery_map)

    # 最近一次编程题动态测试失败：作为掌握度诊断之外的“编码行为证据”。
    failure_types = set()
    entry = _latest_student_exam(request, student_id)
    if entry:
        for item in entry.get("programming", []):
            failure_types.update((item.get("sandbox") or {}).get("failure_types") or [])
    code_advice = []
    mapping = {
        "timeout": {"type": "timeout", "title": "算法效率训练", "advice": "优先练习循环边界、时间复杂度和减少重复计算。", "kp_ids": [23, 24]},
        "runtime_error": {"type": "runtime_error", "title": "运行安全训练", "advice": "优先检查数组下标、指针有效性和输入边界。", "kp_ids": [40, 42]},
        "resource_limit": {"type": "resource_limit", "title": "资源使用训练", "advice": "复习数组容量、动态内存分配与释放。", "kp_ids": [36, 46]},
        "wrong_answer": {"type": "wrong_answer", "title": "逻辑与边界训练", "advice": "用样例、边界值和手工跟踪验证算法逻辑。", "kp_ids": [23, 27]},
    }

    code_advice = [mapping[k] for k in sorted(failure_types) if k in mapping]
    from utils.code_remediation import build_plan
    remediation_plan = build_plan(failure_types)

    weak_ids = sorted(
        (k for k, m in mastery_map.items() if m < 0.4),
        key=lambda k: mastery_map[k],
    )
    recheck = {"days": 3, "text": "建议 3 天后复诊，系统将更新进步曲线"}

    if not weak_ids:
        return {
            "student_id": student_id,
            "summary": {"total_weak": 0, "root_count": 0,
                        "average_mastery": round(float(np.mean(list(mastery_map.values()))), 4)},
            "diagnosis": [], "stages": [], "recheck": recheck, "code_advice": code_advice, "code_remediation": remediation_plan,
        }

    from utils.analysis import build_learning_path, build_root_cause_analysis
    lp = build_learning_path(kg, mastery_map)
    root_cause = build_root_cause_analysis(kg, mastery_map)
    class_matrix = _get_class_mastery_matrix(request, all_kp_ids)

    diagnosis = []
    for kp_id in weak_ids:
        from utils.error_patterns import get_error_patterns_resolved
        pat = get_error_patterns_resolved(kp_id, limit=3)
        student_m = mastery_map[kp_id]
        class_list = class_matrix.get(kp_id, [])
        class_avg = float(np.mean(class_list)) if class_list else 0.0
        diagnosis.append({
            "kp_id": kp_id,
            "kp_name": kg.get_kp_name(kp_id),
            "chapter": kg.nodes[kp_id].chapter,
            "mastery": round(student_m, 4),
            "class_avg": round(class_avg, 4),
            "peer_pct": round(_percentile(student_m, class_list), 4),
            "errors": pat["errors"],
            "practices": pat["practices"],
            "practice_questions": pat["practice_questions"],
            "ladder": pat["ladder"],
        })

    return {
        "student_id": student_id,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "model_metadata": model_metadata(request),
        "summary": {
            "total_weak": len(weak_ids),
            "root_count": root_cause.get("root_count", 0),
            "average_mastery": round(float(np.mean(list(mastery_map.values()))), 4),
        },
        "diagnosis": diagnosis,
        "stages": _build_stages(lp["path"], kg),
        "recheck": recheck,
        "code_advice": code_advice,
        "code_remediation": remediation_plan,
    }



def _queue_practice_evidence(request, raw_student_id, question, correct, submission_id=None):
    from utils.student_id import parse_student_id
    sid = parse_student_id(raw_student_id)
    # 新的练习证据先落盘排队，等待显式重新训练；当前神经模型仍为最近一次完整版本，
    # 会话统计则立即更新。
    from utils.student_id import resolve_raw_student_id
    from utils.diagnosis_state import atomic_json, pending_payload
    from pathlib import Path as FilePath
    from contextlib import nullcontext
    import uuid
    lock = getattr(request.app.state, '_train_lock', None)
    with lock if lock is not None else nullcontext():
        proc = getattr(request.app.state, 'data_processor', None)
        if proc is not None:
            raw = resolve_raw_student_id(raw_student_id, proc) or str(raw_student_id)
            event = submission_id or uuid.uuid4().hex
            changed = proc.add_record(raw, 'practice:' + question['id'], [question['kp_id']], int(correct),
                                      event_id=f'practice:{sid}:{event}')
            if changed:
                state = request.app.state
                state._data_mutation_revision = getattr(state, '_data_mutation_revision', 0) + 1
                state.model_update_pending = True
                state.practice_evidence_pending = getattr(state, 'practice_evidence_pending', 0) + 1
                meta = dict(getattr(state, 'model_metadata', {}) or {})
                meta['stale'] = True
                state.model_metadata = meta
                if proc.source_type == 'synthetic': proc.source_type = 'synthetic_and_observed'
                state.pending_dirty = True
            state = request.app.state
            if getattr(state, 'diagnosis_data_dir', None) and getattr(state, 'pending_dirty', False):
                try:
                    atomic_json(FilePath(state.diagnosis_data_dir) / 'diagnosis_pending.json',
                                pending_payload(proc, getattr(state, 'model_metadata', {})))
                    state.pending_dirty = False
                except OSError as exc:
                    raise HTTPException(503, '练习已记录，诊断证据暂未落盘，请使用同一提交重试') from exc


class RemediationSubmit(BaseModel):
    question_id: str
    answer: str
    stage: Optional[str] = None

@router.post("/code-remediation/{student_id}/start")
def start_code_remediation(request: Request, student_id: int = Depends(resolve_sid)):
    require_student_or_teacher(request, student_id)
    prescription = get_prescription(request, student_id)
    plan = prescription.get('code_remediation')
    if not plan or not plan.get('baseline'):
        raise HTTPException(409, '当前没有需要专项训练的编程薄弱证据')
    return tasks.start(student_id, plan)

@router.post("/code-remediation/{student_id}/{task_id}/submit")
def submit_code_remediation(request: Request, task_id: str, payload: RemediationSubmit, student_id: int = Depends(resolve_sid)):
    require_student_or_teacher(request, student_id)
    current = tasks.get(task_id)
    if not current or current['student_id'] != str(student_id):
        raise HTTPException(404, '专项任务不存在')
    from utils.question_bank import get_question_by_id
    q=get_question_by_id(payload.question_id)
    if not q: raise HTTPException(status_code=404, detail="题目不存在")
    stage = payload.stage or current['stage']
    if stage not in {'baseline', 'training', 'posttest'}:
        raise HTTPException(422, '训练阶段无效')
    correct=payload.answer.strip().upper()==q['answer'].strip().upper()
    # 把任务裁决与其去重后的证据作为一个整体操作串行化。
    with tasks.lock:
        existing = next((a for a in current['answers'] if a['question_id'] == payload.question_id and a['stage'] == stage), None)
        if existing:
            correct = bool(existing['correct'])
        else:
            if current['stage'] != stage:
                raise HTTPException(409, '训练阶段已改变，请刷新任务')
            if not tasks.submit(task_id, payload.question_id, correct):
                raise HTTPException(409, '任务状态或题目不匹配')
        event_id=f'remediation:{task_id}:{stage}:{payload.question_id}'
        request.app.state.tracker.add_practice(student_id,payload.question_id,[q['kp_id']],correct,0,
                                               student_answer=payload.answer,submission_id=event_id)
        _queue_practice_evidence(request, student_id, q, correct, event_id)
    return {'correct':correct, 'duplicate':bool(existing), 'task':tasks.result(task_id),
            'model_metadata':model_metadata(request)}

@router.get("/code-remediation/{student_id}/{task_id}")
def get_code_remediation(request: Request, task_id: str, student_id: int = Depends(resolve_sid)):
    require_student_or_teacher(request, student_id)
    task=tasks.get(task_id)
    if not task or task["student_id"] != str(student_id): raise HTTPException(status_code=404, detail="专项任务不存在")
    result=tasks.result(task_id)
    from utils.question_bank import get_question_by_id
    questions=[]
    completed_questions = {a['question_id'] for a in task['answers'] if a['stage'] == task['stage']}
    for qid in task["plan"].get(task["stage"],[]):
        if qid in completed_questions: continue
        q=get_question_by_id(qid)
        if q: questions.append({k:v for k,v in q.items() if k != "answer"})
    return {"task":result,"questions":questions}

@router.get("/teacher/code-remediation-stats")
def teacher_code_remediation_stats(request: Request):
    require_teacher(request)
    return tasks.teacher_stats(student_ids=[row['student_name'] for row in _visible_students(request)])
# ==================== 练习 / 进度 / 错题本 ====================

from utils.progress_tracker import tracker


class PracticeSubmission(BaseModel):
    student_id: Any
    question_id: str
    answer: str
    duration_sec: float = 0
    session_id: Optional[str] = None
    submission_id: Optional[str] = None


@router.post("/practice/submit")
def submit_practice(payload: PracticeSubmission, request: Request):
    """持久化练习的原始作答，便于错题讲解时还原学生当时的答案。"""
    from utils.student_id import parse_student_id
    from utils.item_master import require_practice_key, ItemMasterError
    from utils.question_bank import get_question_by_id
    sid = parse_student_id(payload.student_id)
    require_student_or_teacher(request, sid)
    if len(payload.answer) > 20000 or len(payload.question_id) > 128 or not 0 <= payload.duration_sec <= 86400:
        raise HTTPException(422, "作答长度或学习时长无效")
    try:
        key, item = require_practice_key(payload.question_id)
    except ItemMasterError as exc:
        raise HTTPException(422, str(exc))
    question = get_question_by_id(item["raw_id"])
    if not question:
        raise HTTPException(404, "练习题不存在")
    correct = payload.answer.strip().upper() == str(question["answer"]).strip().upper()
    update, entry = None, None
    if payload.session_id:
        store = request.app.state.grade_store
        entry = store.get_exam(str(payload.student_id), payload.session_id)
        if entry is None:
            entries = store.list_student_sessions(str(payload.student_id))
            entry = next((x for x in entries if x.get('session_id') == payload.session_id), None)
        if entry is None:
            raise HTTPException(404, '该学生不在本次考试中')
    rec = getattr(request.app.state, 'tracker', tracker).add_practice(
        sid, question['id'], [question['kp_id']], correct, payload.duration_sec,
        student_answer=payload.answer, submission_id=payload.submission_id)
    if rec and rec.get('duplicate'):
        correct = bool(rec['correct'])
    if entry is not None:
        update = store.apply_practice_result(payload.session_id, entry['student_id'], question['kp_id'],
                                            correct, question['id'], payload.submission_id)
    _queue_practice_evidence(request, payload.student_id, question, correct, payload.submission_id)
    return {"correct": correct, "correct_answer": question["answer"], "analysis": question.get("analysis", ""),
            "question_id": question["id"], "item_key": key, "error_pattern": question.get("error_pattern"),
            "duplicate": bool(rec and rec.get("duplicate")),
            "evidence_update": update, "model_metadata": model_metadata(request)}

@router.get("/progress/{student_id}")
def get_student_progress(request: Request, student_id: int = Depends(resolve_sid)):
    require_student_or_teacher(request, student_id)
    """进步曲线数据：每日学习时长 / 正确率趋势 / 掌握度快照序列"""
    return getattr(request.app.state, "tracker", tracker).get_progress(student_id)


@router.get("/wrongbook/{student_id}")
def get_student_wrongbook(request: Request, student_id: int = Depends(resolve_sid)):
    require_student_or_teacher(request, student_id)
    """错题本：错题 + 题干 + 选项 + 关联错因（最近一次做对的题自动移出）"""
    return getattr(request.app.state, "tracker", tracker).get_wrongbook(student_id)


# ==================== 诊断增强（阶段二 · A轨） ====================

@router.get("/profile/{student_id}")
@consistent_diagnosis
def get_student_profile(student_id: int = Depends(resolve_sid), mc_samples: int = 20, request: Request = None):
    """多维能力画像：掌握度(含 dropout 置信区间) + 正确率 + 答题速度 + 稳定性"""
    require_student_or_teacher(request, student_id)
    require_ready(request)
    if not 2 <= mc_samples <= 100: raise HTTPException(422, "采样次数必须为2~100")
    kg = request.app.state.kg
    all_kp_ids = kg.get_all_kp_ids()
    from utils.enhanced import build_profile
    return build_profile(request.app.state.tracker, request.app.state.model, kg,
                         request.app.state.device, student_id, all_kp_ids, mc_samples,
                         model_student_id=internal_student_id(request, student_id))


@router.get("/explain/{student_id}/{kp_id}")
@consistent_diagnosis
def get_explanation(student_id: int = Depends(resolve_sid), kp_id: int = Path(...), request: Request = None):
    """诊断可解释性：为什么该知识点掌握度低（错因 + 前置依赖 + 做题记录）"""
    require_student_or_teacher(request, student_id)
    mastery_map = _get_mastery_map(request, student_id)
    kg = request.app.state.kg
    from utils.enhanced import explain_kp
    return explain_kp(request.app.state.tracker, kg, mastery_map, student_id, kp_id)


@router.get("/progress-delta/{student_id}")
def get_progress_delta(student_id: int = Depends(resolve_sid), request: Request = None):
    """处方前后掌握度差值（描述性，不下因果结论）"""
    require_student_or_teacher(request, student_id)
    from utils.enhanced import mastery_delta
    return mastery_delta(request.app.state.tracker, student_id)


@router.get("/report/{student_id}")
@consistent_diagnosis
def get_diagnosis_report(request: Request, student_id: int = Depends(resolve_sid)):
    require_student_or_teacher(request, student_id)
    """生成诊断报告（HTML）并保存到报告目录，返回保存路径与下载地址"""
    require_ready(request)
    dp = request.app.state.data_processor
    if not dp or len(dp.records) == 0:
        raise HTTPException(status_code=400, detail="暂无成绩数据，请先上传成绩单")
    try:
        from utils.report_generator import generate_student_report
        result = generate_student_report(
            request.app.state.kg, request.app.state.model, dp,
            request.app.state.device, internal_student_id(request, student_id), out_dir=__import__('api.routers.grading', fromlist=['_dir'])._dir(),
            display_student_id=student_id, metadata=model_metadata(request))
        from utils.report_access import register_report
        from api.routers.grading import _dir
        result['download_url'] = register_report(request, _dir(), result['filename'], [student_id])
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=503,
                            detail=f"报告生成失败（模型可能正在重建）：{e}")
    return result
