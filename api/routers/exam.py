"""
考试会话/试卷/作业/自动组卷路由：
- /api/exam-sessions*、/api/papers、/api/paper/*
- /api/auto-paper、/api/homework*、/api/ladder、/api/prescription
- /api/practice/*、/api/error-patterns
"""

from typing import Optional, List, Dict, Any, Union
from fastapi import APIRouter, Depends, Path, HTTPException, Body, Query, Request
from pydantic import BaseModel
from datetime import datetime
import copy
import uuid
from api.security import require_teacher, require_student_or_teacher, require_authenticated, same_student_id
from api.routers.diagnosis import consistent_diagnosis
from utils.diagnosis_state import require_ready, internal_student_id

router = APIRouter(prefix="/api", tags=["Exam Sessions & Papers"])


# 依赖：从 app.state 获取共享状态
def get_kg(request: Request):
    return request.app.state.kg


def get_model(request: Request):
    return request.app.state.model


def get_data_processor(request: Request):
    return request.app.state.data_processor


def get_device(request: Request):
    return request.app.state.device


def get_grade_store(request: Request):
    return request.app.state.grade_store


def get_exam_sessions(request: Request):
    return request.app.state.exam_sessions


def get_hw_manager(request: Request):
    return request.app.state.hw_manager


def get_paper_bank(request: Request):
    return request.app.state.paper_bank


def get_exam_bank(request: Request):
    return request.app.state.exam_bank


# 依赖：学号解析
from utils.student_id import resolve_sid, parse_student_id


# ==================== 请求体模型 ====================

class ExamSessionCreate(BaseModel):
    name: str = "未命名考试"


class PaperSubmit(BaseModel):
    student_id: Optional[str] = None
    answers: Dict[str, Any] = {}


class HomeworkCreate(BaseModel):
    title: str
    question_ids: List[str]
    deadline: str = ""
    target: str = "all"


class HomeworkSubmit(BaseModel):
    student_id: Union[str, int]
    answers: Dict[str, str]
    duration_sec: float = 0


class TargetedHomeworkCreate(BaseModel):
    title: str
    student_ids: List[str]
    kp_ids: List[int]
    deadline: str = ""
    question_count: int = 6


# ==================== 考试会话 ====================

@router.post("/exam-sessions")
def create_exam_session(request: Request, req: ExamSessionCreate):
    """创建一次考试的业务边界；后续批改、诊断、练习均应携带该 id。"""
    claims = require_teacher(request)
    exam_sessions = request.app.state.exam_sessions
    return exam_sessions.create(req.name, owner_id=claims.get("sub"))


@router.get("/exam-sessions")
def list_exam_sessions(limit: int = 20, request: Request = None):
    """列出最近考试会话，供流程页恢复未完成闭环。"""
    exam_sessions = request.app.state.exam_sessions
    require_teacher(request)
    visible = []
    for item in exam_sessions.list(100):
        try:
            _require_session_teacher(request, item["id"])
            visible.append(item)
        except HTTPException as exc:
            if exc.status_code not in {403, 404}:
                raise
    return {"sessions": visible[:max(1, min(limit, 100))]}


@router.get("/my/exam-sessions")
def list_my_exam_sessions(request: Request, limit: int = Query(20, ge=1, le=100)):
    """登录学生本人的考试入口；只列已批改会话，不返回班级学生信息。"""
    claims = require_authenticated(request, allow_demo=False)
    if claims.get("role") != "student":
        raise HTTPException(403, "仅学生可访问本人考试列表")
    grade_store = request.app.state.grade_store
    session_store = request.app.state.exam_sessions
    entries = {}
    if hasattr(grade_store, "list_student_sessions"):
        for entry in grade_store.list_student_sessions(claims["sub"]):
            entries[entry["session_id"]] = (entry["student_id"], entry)
    else:
        for student_id, rows in grade_store.list_all().items():
            if not same_student_id(student_id, claims["sub"]):
                continue
            for entry in rows:
                if entry.get("session_id"):
                    entries[entry["session_id"]] = (student_id, entry)
    sessions = []
    for session_id, (student_id, entry) in entries.items():
        session = session_store.get(session_id)
        if not session:
            continue
        pending = len(entry.get("needs_review") or [])
        # 不透出 owner_id、其他学生的复核状态或班级统计。
        sessions.append({key: session[key] for key in ("id", "name", "created_at", "updated_at") if key in session})
        sessions[-1].update({"title": session.get("name", "未命名考试"), "student_id": student_id,
                             "graded_at": entry.get("timestamp"), "pending_review": pending,
                             "provisional": pending > 0,
                             "status": "review_pending" if pending else ("rechecked" if entry.get("reassessments") else "diagnosed")})
    sessions.sort(key=lambda item: item.get("updated_at") or item.get("graded_at") or item.get("created_at") or "", reverse=True)
    sessions = sessions[:limit]
    return {"sessions": sessions, "latest_session_id": sessions[0]["id"] if sessions else None}


def _require_session_teacher(request, session_id):
    claims = require_teacher(request)
    session = request.app.state.exam_sessions.get(session_id)
    if not session:
        raise HTTPException(404, "考试会话不存在")
    if claims.get("role") in {"admin", "demo"}:
        return
    owner_id = session.get("owner_id")
    if owner_id and owner_id != claims.get("sub"):
        raise HTTPException(403, "只能访问本人创建的考试会话")
    entries = request.app.state.grade_store.get_session_exams(session_id)
    if not entries and not owner_id:
        raise HTTPException(403, "旧考试会话缺少归属，请联系管理员确认")
    for sid, entry in entries.items():
        scan_owner = (entry.get("scan_source") or {}).get("confirmed_by")
        if scan_owner and scan_owner != claims.get("sub"):
            raise HTTPException(403, "只能访问本人处理的扫描考试")
        require_student_or_teacher(request, sid)


def _session_mastery(entry: Dict) -> Dict[int, float]:
    """将已落库的维度级结果转换为会话内知识点掌握度。"""
    result = {}
    for raw_kp, value in (entry.get("kp_mastery") or {}).items():
        try:
            result[int(raw_kp)] = float(value.get("score", 0.0))
        except (TypeError, ValueError, AttributeError):
            continue
    return result


def _require_student_session_access(request, session_id, student_id):
    """Individual exam routes must enforce both student and exam ownership."""
    claims = require_student_or_teacher(request, student_id)
    session = request.app.state.exam_sessions.get(session_id)
    if not session:
        raise HTTPException(404, "考试会话不存在")
    if claims.get("role") == "teacher":
        owner = session.get("owner_id")
        if owner and owner != claims.get("sub"):
            raise HTTPException(403, "只能访问本人创建的考试会话")
    entries = request.app.state.grade_store.get_session_exams(session_id)
    if not entries:
        raise HTTPException(409, "该考试尚无已批改答卷")
    entry = next((entry for sid, entry in entries.items()
                  if same_student_id(sid, student_id)), None)
    if entry is None:
        raise HTTPException(404, "该学生不在本次考试会话中")
    if claims.get("role") == "teacher":
        scanner = (entry.get("scan_source") or {}).get("confirmed_by")
        if scanner and scanner != claims.get("sub"):
            raise HTTPException(403, "只能访问本人处理的扫描考试")
    return session, entry, claims


def _build_session_diagnosis(session_id: str, request=None, student_id=None) -> Dict:
    exam_sessions = request.app.state.exam_sessions
    grade_store = request.app.state.grade_store
    kg = request.app.state.kg

    session = exam_sessions.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="考试会话不存在或已失效")
    exams = grade_store.get_session_exams(session_id)
    if student_id is not None:
        exams = {sid: entry for sid, entry in exams.items() if same_student_id(sid, student_id)}
    if not exams:
        raise HTTPException(status_code=409, detail="该考试尚无已批改答卷")

    students, totals, counts = [], {}, {}
    pending_total = 0
    practice_total = 0
    for student_id, entry in exams.items():
        mastery = _session_mastery(entry)
        pending = len(entry.get("needs_review") or [])
        pending_total += pending
        for kp_id, score in mastery.items():
            totals[kp_id] = totals.get(kp_id, 0.0) + score
            counts[kp_id] = counts.get(kp_id, 0) + 1
        from utils.analysis import build_root_cause_analysis, build_learning_path
        root = build_root_cause_analysis(kg, mastery) if kg and mastery else {"roots": []}
        path = build_learning_path(kg, mastery) if kg and mastery else {"path": []}
        progress_compare = []
        student_practice_total = 0
        for raw_kp, value in sorted((entry.get("kp_mastery") or {}).items()):
            if not isinstance(value, dict):
                continue
            try:
                practice_count = int(value.get("practice_count", 0) or 0)
                if practice_count <= 0:
                    continue
                kp_id = int(raw_kp)
                baseline = float(value.get("baseline_score", value.get("score", 0.0)) or 0.0)
                current = float(value.get("score", 0.0) or 0.0)
            except (TypeError, ValueError):
                continue
            student_practice_total += practice_count
            progress_compare.append({
                "kp_id": kp_id,
                "kp_name": kg.get_kp_name(kp_id) if kg else f"知识点 {kp_id}",
                "baseline": round(baseline, 4),
                "current": round(current, 4),
                "delta": round(current - baseline, 4),
                "practice_count": practice_count,
                "practice_correct": int(value.get("practice_correct", 0) or 0),
            })
        practice_total += student_practice_total
        students.append({
            "student_id": student_id,
            "mastery": mastery,
            "progress_compare": progress_compare,
            "practice_total": student_practice_total,
            "pending_review": pending,
            "provisional": pending > 0,
            "root_causes": root.get("roots", []),
            "learning_path": path.get("path", []),
            "stages": path.get("stages", []),
            "reassessments": copy.deepcopy(entry.get("reassessments") or []),
            "evidence_updated_at": entry.get("practice_updated_at") or entry.get("timestamp"),
            "mastery_source": "本次考试与处方练习证据",
            "evidence_metadata": {
                "source": "session_grade_and_practice",
                "evidence_count": len(entry.get("answer_records") or []) + sum(int(value.get("practice_count", 0) or 0)
                    for value in (entry.get("kp_mastery") or {}).values() if isinstance(value, dict)),
                "graded_at": entry.get("timestamp"),
                "baseline_at": entry.get("timestamp"),
                "updated_at": entry.get("practice_updated_at") or entry.get("timestamp"),
            },
        })
    class_weak = []
    for kp_id, total in totals.items():
        score = total / counts[kp_id]
        class_weak.append({"kp_id": kp_id,
                           "kp_name": kg.get_kp_name(kp_id) if kg else f"知识点 {kp_id}",
                           "avg_mastery": round(score, 4),
                           "student_count": counts[kp_id]})
    class_weak.sort(key=lambda x: x["avg_mastery"])
    status = "review_pending" if pending_total else ("rechecked" if practice_total else "diagnosed")

    # 班级级的 stages
    all_weak_mastery = {}
    for kp_id, total in totals.items():
        all_weak_mastery[kp_id] = total / counts[kp_id]
    from utils.analysis import build_learning_path
    class_stages = build_learning_path(kg, all_weak_mastery) if kg and all_weak_mastery else {"stages": []}

    return {"session": session, "status": status,
            "provisional": pending_total > 0, "pending_review_total": pending_total,
            "practice_total": practice_total, "student_count": len(students), "class_weak_kps": class_weak[:10],
            "students": students,
            "stages": class_stages.get("stages", [])}


@router.get("/exam-sessions/{session_id}/diagnosis")
def get_session_diagnosis(session_id: str = Path(...), request: Request = None):
    """会话级闭环诊断：本次班级薄弱点、个人根因和学习路径。"""
    _require_session_teacher(request, session_id)
    diagnosis = _build_session_diagnosis(session_id, request)
    exam_sessions = request.app.state.exam_sessions
    exam_sessions.set_status(session_id, diagnosis["status"])
    return diagnosis


@router.get("/exam-sessions/{session_id}/students/{student_id}/diagnosis")
def get_session_student_diagnosis(session_id: str = Path(...), student_id: str = Path(...), request: Request = None):
    """只读取该学生在该次考试中的结果，不回退到 Demo 数据。"""
    _require_student_session_access(request, session_id, student_id)
    diagnosis = _build_session_diagnosis(session_id, request, student_id=student_id)
    for student in diagnosis["students"]:
        if same_student_id(student["student_id"], student_id):
            public_session = {key: value for key, value in diagnosis["session"].items() if key != "owner_id"}
            public_session["status"] = diagnosis["status"]
            return {"session": public_session, "status": diagnosis["status"], **student}
    raise HTTPException(status_code=404, detail="该学生不在本次考试中")


class ReassessRequest(BaseModel):
    student_id: str
    min_practice_count: int = 3


@router.post("/exam-sessions/{session_id}/students/{student_id}/reassess")
def reassess_student(session_id: str = Path(...), student_id: str = Path(...), req: ReassessRequest = None, request: Request = None):
    """触发二次诊断（重新评估）"""
    _session, entry, _claims = _require_student_session_access(request, session_id, student_id)
    if req is None or not same_student_id(req.student_id, student_id) or req.min_practice_count < 1:
        raise HTTPException(422, "请提交匹配的学号和有效的复测练习量")
    exam_sessions = request.app.state.exam_sessions
    grade_store = request.app.state.grade_store

    # 统计练习总量
    total_practice = 0
    for kp_data in (entry.get("kp_mastery") or {}).values():
        if isinstance(kp_data, dict):
            total_practice += int(kp_data.get("practice_count", 0) or 0)

    if total_practice < req.min_practice_count:
        raise HTTPException(status_code=409, detail=f"练习量不足（当前 {total_practice} 题，需至少 {req.min_practice_count} 题）")

    # 复测追加独立快照，保留首次考试基线和练习证据，不新建答卷。
    diagnosis = _build_session_diagnosis(session_id, request, student_id=student_id)
    student_diag = diagnosis["students"][0]
    snapshot = {"id": "reassess_" + uuid.uuid4().hex[:12],
                "created_at": datetime.now().isoformat(timespec="seconds"),
                "mastery": copy.deepcopy(student_diag["mastery"]),
                "progress_compare": copy.deepcopy(student_diag["progress_compare"]),
                "practice_total": total_practice}
    if hasattr(grade_store, "record_reassessment"):
        if not grade_store.record_reassessment(entry["student_id"], session_id, snapshot):
            raise HTTPException(409, "成绩已变化，请刷新后重试复测")
    elif hasattr(grade_store, "_save") and hasattr(grade_store, "data"):
        entry.setdefault("reassessments", []).append(snapshot)
        grade_store._save()
    else:
        raise HTTPException(503, "成绩仓储尚不支持复测快照，请先升级仓储")

    # 更新会话状态
    exam_sessions.set_status(session_id, "rechecked")

    # 返回最新诊断对比
    diagnosis = _build_session_diagnosis(session_id, request, student_id=student_id)
    student_diag = None
    for s in diagnosis["students"]:
        if same_student_id(s["student_id"], student_id):
            student_diag = s
            break

    return {
        "session": {key: value for key, value in diagnosis["session"].items() if key != "owner_id"},
        "status": diagnosis["status"],
        "message": "二次诊断完成，已保存独立快照并保留原考试基线",
        "snapshot": snapshot,
        "practice_total": total_practice,
        "progress_compare": student_diag.get("progress_compare", []) if student_diag else [],
    }


# ==================== 期末试卷 ====================

class PaperSubmit(BaseModel):
    student_id: Optional[str] = None
    answers: Dict[str, Any] = {}


@router.get("/papers")
def api_papers(request: Request = None):
    """可用试卷列表"""
    require_authenticated(request)
    paper_bank = request.app.state.paper_bank
    return {"papers": paper_bank.list_papers()}


@router.get("/paper/{paper_id}")
def api_paper_detail(paper_id: str = Path(...), request: Request = None):
    """试卷题面（剔除答案与参考代码，防泄题）"""
    require_authenticated(request)
    paper_bank = request.app.state.paper_bank
    try:
        return paper_bank.paper_view(paper_id)
    except paper_bank.PaperNotFound as e:
        raise HTTPException(status_code=404, detail=str(e)) from e


@router.post("/paper/{paper_id}/submit")
def api_paper_submit(request: Request, paper_id: str = Path(...), req: PaperSubmit = None):
    """交卷批改：客观题确定性判分，未验证的程序保留待复核。"""
    claims = require_authenticated(request)
    if req is None:
        raise HTTPException(422, "请提交答卷")
    student_id = req.student_id
    if student_id is None:
        if claims.get("role") == "student":
            student_id = str(claims["sub"])
        elif claims.get("role") != "demo":
            raise HTTPException(422, "教师代交卷必须指定学生")
    if student_id is not None:
        require_student_or_teacher(request, student_id)
    paper_bank = request.app.state.paper_bank
    try:
        result = paper_bank.grade(paper_id, req.answers, student_id)
    except paper_bank.PaperNotFound as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    try:
        paper_bank.save_result(result)
    except OSError as e:
        print(f"[警告] 试卷批改结果落盘失败（不影响本次返回）：{e}")
    return result


@router.get("/paper/{paper_id}/result/{student_id}")
def api_paper_result(paper_id: str = Path(...), student_id: str = Path(...), request: Request = None):
    """某学生该试卷的最近一次交卷结果"""
    require_student_or_teacher(request, student_id)
    paper_bank = request.app.state.paper_bank
    r = paper_bank.latest_result(paper_id, student_id)
    if r is None:
        raise HTTPException(status_code=404, detail="该学生尚无本卷交卷记录")
    return r


@router.get("/paper/{paper_id}/results")
def api_paper_results(paper_id: str = Path(...), request: Request = None):
    """本卷全部交卷记录概览（教师端：班级得分与共性薄弱知识点）"""
    require_teacher(request)
    paper_bank = request.app.state.paper_bank
    try:
        paper = paper_bank.load_paper(paper_id)
    except paper_bank.PaperNotFound as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    rows = []
    for row in paper_bank.load_results(paper_id):
        try:
            require_student_or_teacher(request, row.get("student_id"))
            rows.append(row)
        except HTTPException as exc:
            if exc.status_code != 403:
                raise

    latest: Dict[str, Dict] = {}
    for r in rows:
        sid = str(r.get("student_id"))
        if sid and sid != "None":
            latest[sid] = r

    from collections import Counter
    weak_counter: Counter = Counter()
    weak_names: Dict[int, str] = {}
    for r in latest.values():
        for w in r.get("weak_kps") or []:
            weak_counter[w["kp_id"]] += 1
            weak_names[w["kp_id"]] = w.get("kp_name")

    scored = [(sid, r["score"]["got"], r["score"]["full"])
              for sid, r in latest.items() if r.get("score", {}).get("full")
              and isinstance(r.get("score", {}).get("got"), (int, float))]
    pending = [{"student_id": sid, "got": None, "full": r.get("score", {}).get("full"),
                "pending_count": r.get("score", {}).get("pending_count", 0),
                "judged_got": r.get("score", {}).get("judged_got"),
                "judged_full": r.get("score", {}).get("judged_full")}
               for sid, r in latest.items() if r.get("score", {}).get("got") is None]
    avg = round(sum(g for _s, g, _f in scored) / len(scored), 4) if scored else None

    return {
        "paper_id": paper_id, "title": paper.get("title"),
        "submission_count": len(rows), "student_count": len(latest),
        "avg_score": avg,
        "scored_student_count": len(scored), "pending_student_count": len(pending),
        "full_score": next((r.get("score", {}).get("full") for r in latest.values()), None),
        "common_weak_kps": [
            {"kp_id": kp, "kp_name": weak_names.get(kp), "student_count": c,
             "ratio": round(c / len(latest), 4) if latest else None}
            for kp, c in weak_counter.most_common(10)],
        "students": [{"student_id": sid, "got": g, "full": f}
                     for sid, g, f in sorted(scored, key=lambda x: -x[1])] + pending,
    }


@router.get("/paper/{paper_id}/prescription/{student_id}")
def api_paper_prescription(paper_id: str = Path(...), student_id: str = Path(...), request: Request = None):
    """本次考试专属处方：按薄弱知识点给出错因、可作答练习题与分阶段路径。"""
    require_student_or_teacher(request, student_id)
    paper_bank = request.app.state.paper_bank
    kg = request.app.state.kg

    r = paper_bank.latest_result(paper_id, student_id)
    if r is None:
        raise HTTPException(status_code=404,
                            detail="该学生尚无本卷交卷记录，无法生成处方")

    mastery_map = {w["kp_id"]: w["mastery"] for w in (r.get("kp_summary") or [])}
    thr = paper_bank.WEAK_THRESHOLD
    if not mastery_map:
        return {"paper_id": paper_id, "student_id": str(student_id),
                "source": "本次考试批改结果（未并入历史诊断底座）",
                "summary": {"total_weak": 0, "root_count": 0, "accuracy": None},
                "diagnosis": [], "stages": [], "skipped": r.get("skipped") or [],
                "pending_kps": r.get("pending_kps") or [],
                "pending_count": r.get("score", {}).get("pending_count", 0),
                "notes": ["本次考试未产生可判分的知识点，待复核题目暂不作为掌握度证据"]}

    from utils.analysis import build_learning_path, build_root_cause_analysis
    lp = build_learning_path(kg, mastery_map, threshold=thr)
    root_cause = build_root_cause_analysis(kg, mastery_map, threshold=thr)

    diagnosis = []
    for w in r.get("weak_kps") or []:
        from utils.error_patterns import get_error_patterns_resolved
        pat = get_error_patterns_resolved(w["kp_id"], limit=3)
        diagnosis.append({
            "kp_id": w["kp_id"], "kp_name": w["kp_name"], "chapter": w["chapter"],
            "mastery": w["mastery"], "got": w["got"], "full": w["full"],
            "question_nos": w["question_nos"], "correct_nos": w["correct_nos"],
            "errors": pat["errors"], "practices": pat["practices"],
            "practice_questions": pat["practice_questions"], "ladder": pat["ladder"],
        })

    return {
        "paper_id": paper_id, "student_id": str(student_id),
        "title": r.get("title"),
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": "本次考试批改结果（未并入历史诊断底座）",
        "summary": {"total_weak": len(diagnosis),
                    "root_count": root_cause.get("root_count", 0),
                    "accuracy": r.get("score", {}).get("accuracy"),
                    "scored_kp_count": len(mastery_map)},
        "diagnosis": diagnosis,
        "stages": request.app.state._build_stages(lp["path"], kg) if lp.get("path") else [],
        "skipped": r.get("skipped") or [],
        "pending_kps": r.get("pending_kps") or [],
        "pending_count": r.get("score", {}).get("pending_count", 0),
        "notes": [
            "本处方只反映本次期末考试的表现，与「学习处方」页的历史诊断口径不同。",
            "未验证程序的静态分析仅供复核参考，暂不计入正式分数和知识点掌握度。",
        ],
    }


# ==================== 作业布置 ====================

def _teacher_target(request, target):
    """全班发布在认证模式下固定为教师自己的已审核学生集合。"""
    claims = require_teacher(request)
    if claims.get("role") in {"admin", "demo"}:
        return target
    from api.routers import auth
    if target == "all":
        students = [sid for sid in auth._load()["users"] if auth.teacher_can_access_student(str(claims["sub"]), sid)]
        if not students:
            raise HTTPException(409, "当前班级没有已审核学生，无法发布作业")
    elif isinstance(target, str) and target.startswith("students:"):
        students = [sid.strip() for sid in target.removeprefix("students:").split(",") if sid.strip()]
        if not students:
            raise HTTPException(422, "作业分配名单不能为空")
        for sid in students:
            require_student_or_teacher(request, sid)
    else:
        raise HTTPException(422, "请按所属班级或指定学生发布作业")
    return "students:" + ",".join(sorted({str(parse_student_id(sid)) for sid in students}))


def _require_homework(request, hw_id, student_id=None):
    claims = (require_teacher(request) if student_id is None else require_student_or_teacher(request, student_id))
    detail = request.app.state.hw_manager.get_detail(hw_id)
    if not detail:
        raise HTTPException(404, "作业不存在")
    if claims.get("role") in {"admin", "demo"}:
        return detail
    owner_id = detail.get("owner_id")
    if claims.get("role") == "teacher":
        if owner_id:
            if owner_id != str(claims["sub"]):
                raise HTTPException(403, "只能访问本人发布的作业")
        else:
            targets = str(detail.get("target", "all"))
            if not targets.startswith("students:"):
                raise HTTPException(403, "旧作业缺少归属，请联系管理员确认")
            _teacher_target(request, targets)
    if student_id is not None:
        if owner_id:
            from api.routers.auth import teacher_can_access_student, _load
            owner = _load()["users"].get(owner_id, {})
            if owner.get("role") != "admin" and not teacher_can_access_student(owner_id, str(student_id)):
                raise HTTPException(403, "该作业不属于当前学生的班级")
        if not request.app.state.hw_manager.get_detail(hw_id, student_id=student_id):
            raise HTTPException(404, "作业不存在或未分配给当前学生")
    return detail


def _visible_submissions(request, submissions):
    visible = {}
    for sid, submission in submissions.items():
        try:
            require_student_or_teacher(request, sid)
            visible[sid] = submission
        except HTTPException as exc:
            if exc.status_code != 403:
                raise
    return visible

class HomeworkCreate(BaseModel):
    title: str
    question_ids: List[str]
    deadline: str = ""
    target: str = "all"


class HomeworkSubmit(BaseModel):
    student_id: Union[str, int]
    answers: Dict[str, str]
    duration_sec: float = 0


@router.post("/homework")
def create_homework(request: Request, req: HomeworkCreate):
    """教师创建作业：选题组卷 → 发布"""
    claims = require_teacher(request)
    hw_manager = request.app.state.hw_manager
    if not req.title.strip():
        raise HTTPException(status_code=400, detail="作业标题不能为空")
    if not req.question_ids:
        raise HTTPException(status_code=400, detail="至少选择一道题")
    target = _teacher_target(request, req.target)
    hw = hw_manager.create(req.title.strip(), req.question_ids,
                           req.deadline, target, owner_id=claims.get("sub"))
    return {"created": True, "id": hw["id"], "title": hw["title"],
            "question_count": len(hw["question_ids"])}


@router.post("/homework/targeted")
def create_targeted_homework(request: Request, req: TargetedHomeworkCreate):
    """根据班级分析的薄弱知识点，为选定学生群下发定向练习。"""
    claims = require_teacher(request)
    student_ids = sorted({str(resolve_sid(sid)) for sid in req.student_ids})
    if not student_ids or not req.kp_ids:
        raise HTTPException(status_code=400, detail="需要至少一名学生和一个知识点")
    for sid in student_ids:
        require_student_or_teacher(request, sid)
    from utils.question_bank import get_questions
    questions = []
    seen = set()
    # 每个薄弱点先取一道，再补足题量，避免只围绕一个知识点机械重复。
    for kp_id in req.kp_ids:
        for question in get_questions(kp_id=int(kp_id), limit=2):
            if question["id"] not in seen:
                questions.append(question["id"]); seen.add(question["id"])
            if len(questions) >= max(1, min(req.question_count, 20)):
                break
        if len(questions) >= max(1, min(req.question_count, 20)):
            break
    if not questions:
        raise HTTPException(status_code=404, detail="这些知识点暂无可发布的练习题")
    target = "students:" + ",".join(student_ids)
    hw = request.app.state.hw_manager.create(req.title.strip() or "针对性补弱练习", questions, req.deadline, target, owner_id=claims.get("sub"))
    return {"created": True, "id": hw["id"], "title": hw["title"], "student_count": len(student_ids), "question_count": len(questions), "kp_ids": req.kp_ids}


@router.get("/homework/list")
def list_homework(request: Request = None):
    """教师视角：全部作业 + 提交人数 / 平均分"""
    require_teacher(request)
    hw_manager = request.app.state.hw_manager
    dp = request.app.state.data_processor
    total = len(dp.get_all_student_ids()) if dp else 0
    rows = []
    for item in hw_manager.list_all(total):
        try:
            detail = _require_homework(request, item["id"])
            submissions = _visible_submissions(request, detail.get("submissions", {}))
            scores = [float(submission.get("score", 0)) for submission in submissions.values()]
            item["submitted"] = len(submissions)
            item["avg_score"] = round(sum(scores) / len(scores), 1) if scores else None
            rows.append(item)
        except HTTPException as exc:
            if exc.status_code not in {403, 404}:
                raise
    return {"homeworks": rows}


@router.get("/homework/pending/{student_id}")
def homework_pending(student_id: int = Depends(resolve_sid), request: Request = None):
    """学生视角：待完成作业 / 已完成作业（含得分）"""
    require_student_or_teacher(request, student_id)
    hw_manager = request.app.state.hw_manager
    result = hw_manager.get_pending(student_id)
    visible = {"pending": [], "done": []}
    for key in visible:
        for item in result[key]:
            try:
                _require_homework(request, item["id"], student_id)
                visible[key].append(item)
            except HTTPException as exc:
                if exc.status_code not in {403, 404}:
                    raise
    return visible


@router.get("/homework/{hw_id}")
def homework_detail(hw_id: str = Path(...), student_id: Optional[str] = Query(None), request: Request = None):
    """作业详情（学生作答用，不含答案）"""
    hw_manager = request.app.state.hw_manager
    if student_id is not None:
        student_id = parse_student_id(student_id)
    _require_homework(request, hw_id, student_id)
    detail = hw_manager.get_detail(hw_id, hide_answer=True, student_id=student_id)
    if not detail:
        raise HTTPException(status_code=404, detail="作业不存在或未分配给当前学生")
    if student_id is None:
        detail["submissions"] = _visible_submissions(request, detail.get("submissions", {}))
    return detail


@router.post("/homework/{hw_id}/submit")
def submit_homework(request: Request, hw_id: str = Path(...), req: HomeworkSubmit = None):
    """学生提交作业：逐题批改计分，错题自动进错题本，时长计入进步曲线"""
    if req is None:
        raise HTTPException(422, "请提交作业")
    student_id = parse_student_id(req.student_id)
    _require_homework(request, hw_id, student_id)
    hw_manager = request.app.state.hw_manager
    tracker = request.app.state.tracker
    result = hw_manager.submit(hw_id, student_id, req.answers,
                               tracker, req.duration_sec)
    if not result:
        raise HTTPException(status_code=404, detail="作业不存在")
    return result


# ==================== 自动组卷 ====================

@router.post("/auto-paper")
@consistent_diagnosis
def auto_paper(payload: dict, request: Request = None):
    """图谱联动自动组卷：按学生薄弱知识点生成针对性练习卷，可选一键发布为作业"""
    claims = require_authenticated(request)
    from utils.auto_paper import generate_paper
    hw_manager = request.app.state.hw_manager

    student_id = payload.get("student_id")
    count = int(payload.get("count", 10))
    weak_threshold = float(payload.get("weak_threshold", 0.4))
    difficulty_pref = payload.get("difficulty_pref")
    publish = bool(payload.get("publish", False))
    title = (payload.get("title") or "智能组卷练习").strip()
    target = payload.get("target") or "all"
    seed = payload.get("seed")

    if student_id in (None, "", "null") and claims.get("role") == "student":
        student_id = claims["sub"]
    if student_id not in (None, "", "null"):
        require_student_or_teacher(request, student_id)
    if publish:
        require_teacher(request)
        target = _teacher_target(request, target)

    details = None
    sid = None
    if student_id not in (None, "", "null"):
        try:
            require_ready(request)
            sid = parse_student_id(str(student_id))
            kg = request.app.state.kg
            model = request.app.state.model
            device = request.app.state.device
            all_kp_ids = kg.get_all_kp_ids()
            mastery = model.get_student_mastery(internal_student_id(request, student_id), all_kp_ids, device)
            details = []
            for i, kp_id in enumerate(all_kp_ids):
                kp = kg.nodes[kp_id]
                m = float(mastery[i])
                details.append({"kp_id": kp_id, "kp_name": kp.name,
                                "chapter": kp.chapter, "mastery": round(m, 4),
                                "status": "掌握" if m > 0.6 else ("薄弱" if m < 0.4 else "一般")})
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(status_code=503, detail=f"模型重建中，请稍后刷新（{e}）")

    paper = generate_paper(student_id=sid, mastery_details=details,
                           weak_kp_ids=payload.get("weak_kp_ids"),
                           count=count, difficulty_pref=difficulty_pref,
                           weak_threshold=weak_threshold, seed=seed)
    if publish and paper["question_ids"]:
        hw = hw_manager.create(title, paper["question_ids"], None, target, owner_id=claims.get("sub"))
        paper["homework_id"] = hw["id"]
        paper["homework_title"] = hw["title"]
    return paper


# ==================== 错误模式 / 处方 ====================

@router.get("/error-patterns")
def api_error_patterns(kp_ids: str = "", request: Request = None):
    """根据知识点 id 列表返回错误模式与推荐练习"""
    require_authenticated(request)
    from utils.error_patterns import get_error_patterns
    out = {}
    for part in (kp_ids or "").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            kid = int(part)
        except ValueError:
            continue
        out[str(kid)] = get_error_patterns(kid)
    return {"patterns": out}


# /prescription/{student_id} is registered by diagnosis.py. Do not shadow it
# with a placeholder route: generated clients would otherwise see the wrong schema.
