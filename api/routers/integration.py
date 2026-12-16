"""教务 CSV 接口：教师只导出所属学生，兼容原导入列名。"""
import csv
import io
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from api.security import require_teacher, require_student_or_teacher, same_student_id
from utils.diagnosis_state import require_ready, model_metadata
from utils.analysis import WEAK_THRESHOLD, mastery_scores
from api.routers.diagnosis import consistent_diagnosis


router = APIRouter(prefix="/api/integration", tags=["School Integration"])
COLUMNS = ["学号", "题号", "知识点", "对错"]


def _safe_csv_cell(value):
    if isinstance(value, str) and value.lstrip(" \t\r\n").startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def _csv_download(filename, columns, rows):
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow([_safe_csv_cell(value) for value in columns])
    for row in rows:
        writer.writerow([_safe_csv_cell(value) for value in row])
    return Response(content=buffer.getvalue().encode("utf-8-sig"), media_type="text/csv",
                    headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(filename, safe=""),
                             "Cache-Control": "no-store"})


def template_response():
    return _csv_download("成绩导入模板.csv", COLUMNS, [["S001", "Q001", "1,2", 1], ["S001", "Q002", "3", 0]])


def _selected_students(processor, student_id=None, allowed_students=None):
    if processor is None:
        raise HTTPException(409, "暂无答题数据，请先导入成绩")
    selected = {raw: internal for raw, internal in processor.student_map.items()
                if allowed_students is None or raw in allowed_students}
    if student_id is not None:
        selected = {raw: internal for raw, internal in selected.items() if same_student_id(raw, student_id)}
        if not selected:
            raise HTTPException(404, "未找到该学生的答题数据")
    return selected


def records_response(processor, student_id=None, allowed_students=None):
    selected = _selected_students(processor, student_id, allowed_students)
    raw_students = {internal: raw for raw, internal in selected.items()}
    raw_questions = {internal: raw for raw, internal in processor.question_map.items()}
    rows = ([raw_students[record.student_id], raw_questions.get(record.question_id, str(record.question_id)),
             ",".join(str(kp) for kp in record.kp_ids), record.correct]
            for record in processor.records if record.student_id in raw_students)
    return _csv_download("答题明细回传.csv", COLUMNS, rows)


def scores_response(processor, kg=None, model=None, device="cpu", student_id=None,
                    include_mastery=True, allowed_students=None, metadata=None):
    selected = _selected_students(processor, student_id, allowed_students)
    stats = {internal: [0, 0] for internal in selected.values()}
    for record in processor.records:
        if record.student_id in stats:
            stats[record.student_id][0] += 1
            stats[record.student_id][1] += int(record.correct == 1)
    columns = ["学号", "内部编号", "答题总数", "答对数", "正确率(%)"]
    if include_mastery:
        if model is None or kg is None:
            raise HTTPException(503, "诊断模型尚未就绪，可先导出仅答题统计")
        columns += ["模型估计平均掌握度(%)", "模型估计薄弱知识点数", "模型版本", "模型训练时间"]
    rows = []
    for raw, internal in selected.items():
        total, correct = stats[internal]
        row = [raw, internal, total, correct, round(correct / total * 100, 2) if total else 0.0]
        if include_mastery:
            kp_ids = kg.get_all_kp_ids()
            values = mastery_scores(kp_ids, model.get_student_mastery(internal, kp_ids, device)).values()
            row.extend([round(sum(values) / len(values) * 100, 2) if values else 0.0,
                        sum(value < WEAK_THRESHOLD for value in values), (metadata or {}).get("version", "legacy-unversioned"),
                        (metadata or {}).get("trained_at") or "未知"])
        rows.append(row)
    return _csv_download("成绩与诊断汇总.csv", columns, rows)


def _scope(request, student_id=None):
    require_teacher(request)
    if student_id is not None:
        require_student_or_teacher(request, student_id)
    processor = getattr(request.app.state, "data_processor", None)
    allowed = set()
    if processor is not None:
        for raw in processor.student_map:
            try:
                require_student_or_teacher(request, raw)
                allowed.add(raw)
            except HTTPException as exc:
                if exc.status_code != 403:
                    raise
    return processor, allowed


@router.get("/status")
def integration_status(request: Request):
    processor, allowed = _scope(request)
    internal_ids = {processor.student_map[raw] for raw in allowed} if processor is not None else set()
    meta = model_metadata(request)
    return {"import": {"columns": COLUMNS, "template": "/api/integration/template"},
            "export": {"scores": "/api/integration/scores/export", "records": "/api/integration/records/export"},
            "sso": {"configured": False},
            "data": {"students": len(allowed),
                     "records": sum(record.student_id in internal_ids for record in processor.records) if processor else 0,
                     "source_type": getattr(processor, "source_type", "unverified")},
            "model": {key: meta.get(key) for key in ("ready", "version", "trained_at", "stale")}}


@router.get("/template")
def integration_template(request: Request):
    require_teacher(request)
    return template_response()


@router.get("/records/export")
def integration_records_export(request: Request, student_id: str = None):
    processor, allowed = _scope(request, student_id)
    return records_response(processor, student_id, allowed)


@router.get("/scores/export")
@consistent_diagnosis
def integration_scores_export(request: Request, student_id: str = None, include_mastery: bool = True):
    processor, allowed = _scope(request, student_id)
    if include_mastery:
        require_ready(request)
    try:
        return scores_response(processor, getattr(request.app.state, "kg", None),
                               getattr(request.app.state, "model", None), getattr(request.app.state, "device", "cpu"),
                               student_id, include_mastery, allowed, model_metadata(request))
    except HTTPException:
        raise
    except (RuntimeError, IndexError, ValueError) as exc:
        raise HTTPException(503, "模型与当前学生数据尚未同步，可先导出仅答题统计") from exc
