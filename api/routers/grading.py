"""可信批改 API：单份、批量、报告与人工复核共用同一评分器。"""
import csv, html, io, os, threading, uuid
from datetime import datetime
from typing import Any, Dict, Optional
from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from data import exam_bank
from grading import review_queue
from grading.grader import Grader
from grading.rubric import all_dimensions, rubric_stats
from grading.dimension_mapper import collect_question_kps
from utils.student_id import parse_student_id, resolve_raw_student_id, resolve_sid
from api.security import require_teacher, require_student_or_teacher
from contextlib import nullcontext

router = APIRouter(prefix="/api", tags=["Grading & Review"])

class GradeRequest(BaseModel):
    student_id: str = Field(min_length=1, max_length=80)
    answers: Dict[str, Any] = Field(default_factory=dict)
    submit_to_diagnosis: bool = False
    session_id: Optional[str] = None
_review_decision_lock = threading.RLock()

class ReviewRequest(BaseModel):
    item_id: str; verdict: str = Field(pattern="^(correct|wrong|partial)$"); score: Optional[float] = Field(None, ge=0, le=1)
    reviewer: str = "teacher"; comment: str = ""; merge_to_diagnosis: bool = False

def get_grader(r): return r.app.state.grader
def get_grade_store(r): return r.app.state.grade_store
def get_exam_sessions(r): return r.app.state.exam_sessions
def get_tracker(r): return r.app.state.tracker
def get_kg(r): return r.app.state.kg
def get_model(r): return r.app.state.model
def get_data_processor(r): return r.app.state.data_processor
def get_device(r): return r.app.state.device
def _server(name, default=None):
    try:
        from api import server
        return getattr(server, name, default)
    except Exception: return default
def _store(r=None): return get_grade_store(r) if r is not None else _server("grade_store")
def _mark_diagnosis_pending(request):
    state = request.app.state
    lock = getattr(state, '_train_lock', None)
    with lock if lock is not None else nullcontext():
        state._data_mutation_revision = getattr(state, '_data_mutation_revision', 0) + 1
        state.model_update_pending = True
        metadata = dict(getattr(state, 'model_metadata', {}) or {})
        metadata['stale'] = True
        state.model_metadata = metadata

def _backend_review_lock(request, item_id):
    backend = request.app.state.review_queue
    return backend.decision_lock(item_id) if hasattr(backend, 'decision_lock') else nullcontext()
def _dir():
    p=_server("GRADE_REPORTS_DIR", os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))),"data","grade_reports")); os.makedirs(p,exist_ok=True); return p
def _safe_filename(s,limit=64):
    import re
    return re.sub(r"\.{2,}","_",re.sub(r"[^A-Za-z0-9_.-]","_",str(s or "")))[:limit].strip(".") or "unknown"
def _esc_html(s): return html.escape("" if s is None else str(s),quote=True)

def _can_read_student(request, student_id):
    try:
        require_student_or_teacher(request, student_id)
        return True
    except HTTPException as exc:
        if exc.status_code != 403:
            raise
        return False

def _require_entry_read(request, entry):
    claims = require_student_or_teacher(request, entry.get("student_id"))
    owner = (entry.get("scan_source") or {}).get("confirmed_by")
    if owner and claims.get("role") == "teacher" and str(claims.get("sub")) != str(owner):
        raise HTTPException(403, "只能查看本人上传的扫描批改记录")

def _can_read_review(request, item):
    if not _can_read_student(request, item.get("student_id")):
        return False
    entry = get_grade_store(request).get_exam_exact(item.get("student_id"), item.get("session_id"))
    if entry:
        try:
            _require_entry_read(request, entry)
        except HTTPException as exc:
            if exc.status_code == 403:
                return False
            raise
    return True

def _visible_reviews(request, status=None, student_id=None, session_id=None):
    require_teacher(request)
    if student_id:
        require_student_or_teacher(request, student_id)
    return [item for item in request.app.state.review_queue.list_items(status, student_id, session_id)
            if _can_read_review(request, item)]

def _review_stats(items):
    resolved = [x for x in items if x.get("status") == "resolved"]
    verdicts = {}
    for item in resolved:
        key = item.get("verdict") or "unknown"
        verdicts[key] = verdicts.get(key, 0) + 1
    return {"total": len(items), "pending": sum(x.get("status") == "pending" for x in items),
            "resolved": len(resolved), "by_verdict": verdicts}

def _merge_record(request, item, session_id=None):
    """Persist evidence against the processor active under the training lock."""
    from contextlib import nullcontext
    from utils.diagnosis_state import atomic_json, pending_payload
    from pathlib import Path
    lock = getattr(request.app.state, '_train_lock', None)
    with lock if lock is not None else nullcontext():
        dp = get_data_processor(request)
        raw_sid = resolve_raw_student_id(item['student_raw_id'], dp)
        if raw_sid is None:
            return False, '学号尚未纳入诊断模型，成绩和知识点证据已保存'
        qid = item['question_raw_id']
        if qid not in dp.question_map:
            return False, '试题尚未纳入诊断模型，成绩和知识点证据已保存'
        if not item.get('kp_ids'):
            return False, '试题尚未关联知识点'
        changed = dp.add_record(raw_sid, qid, item['kp_ids'], item['correct'],
                                kp_scores=item.get('kp_scores'),
                                event_id=f'exam:{session_id}:{raw_sid}:{qid}' if session_id else item.get('event_id'))
        if changed:
            state = request.app.state
            state._data_mutation_revision = getattr(state, '_data_mutation_revision', 0) + 1
            state.model_update_pending = True
            metadata = dict(getattr(state, 'model_metadata', {}) or {})
            metadata['stale'] = True
            state.model_metadata = metadata
            state.pending_dirty = True
        state = request.app.state
        data_dir = getattr(state, 'diagnosis_data_dir', None)
        if data_dir and getattr(state, 'pending_dirty', False):
            try:
                atomic_json(Path(data_dir) / 'diagnosis_pending.json',
                            pending_payload(dp, getattr(state, 'model_metadata', {})))
                state.pending_dirty = False
            except OSError as exc:
                raise HTTPException(503, '成绩已保存，诊断证据暂未落盘，请重试') from exc
    return True, None


def _parse_batch_csv(text):
    reader=csv.DictReader(io.StringIO((text or "").lstrip("\ufeff").strip()), strict=True)
    fields=[(x or "").strip() for x in (reader.fieldnames or [])]
    if not fields: raise HTTPException(400,"CSV 缺少表头")
    if any(not x for x in fields) or len(set(x.lower() for x in fields)) != len(fields):
        raise HTTPException(400,"CSV 表头不能包含空列或重复列")
    reader.fieldnames=fields; lower=[x.lower() for x in fields]
    sid=next((fields[lower.index(x)] for x in ("学号","student_id","studentid","sid","student") if x in lower),None)
    if sid is None: raise HTTPException(400,"CSV 必须包含学号或 student_id 列")
    qids=[x for x in fields if x!=sid]
    if not qids: raise HTTPException(400,"答题卡缺少题号列")
    rows = []
    seen = set()
    try:
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                raise HTTPException(400, f"CSV 第 {reader.line_num} 行列数与表头不一致")
            raw_sid = str(row.get(sid, "")).strip()
            if not raw_sid:
                raise HTTPException(400, f"CSV 第 {reader.line_num} 行缺少学号")
            normalized = parse_student_id(raw_sid)
            if normalized in seen:
                raise HTTPException(400, f"CSV 学号重复：{raw_sid}")
            seen.add(normalized)
            row[sid] = raw_sid
            rows.append(row)
    except csv.Error as exc:
        raise HTTPException(400, f"CSV 格式不正确：{exc}")
    if not rows: raise HTTPException(400,"CSV 没有学生作答记录")
    return sid,qids,rows

def _grade_one(sid,answers,merge=False,session_id=None,request=None):
    if session_id is not None and request is not None:
        from api.routers.exam import _require_session_teacher
        _require_session_teacher(request, session_id)
    if not answers: raise HTTPException(400,"作答不能为空")
    grader=get_grader(request) if request is not None else Grader()
    unknown = [qid for qid in answers if grader.lookup(qid) is None]
    if unknown: raise HTTPException(400, "题号不存在：" + "、".join(unknown[:10]))
    report=grader.grade_submission(sid,answers,enqueue_review=True,session_id=session_id)
    report["merged_to_diagnosis"]=0
    store=_store(request)
    if store: store.save_exam(sid,report,session_id)
    if request is not None:
        _mark_diagnosis_pending(request)
    if merge and request is not None:
        skipped = []
        for item in report.get("answer_records",[]):
            merged, reason = _merge_record(request, item, session_id)
            report["merged_to_diagnosis"] += int(merged)
            if reason: skipped.append({"question_id": item["question_raw_id"], "reason": reason})
        report["diagnosis_merge_skipped"] = skipped
    return report

def _build_class_excel(items,summary,common,qids,matrix):
    from openpyxl import Workbook
    name=f"class_grade_{datetime.now():%Y%m%d_%H%M%S_%f}.xlsx"; wb=Workbook(); ws=wb.active; ws.title="班级成绩"
    ws.append(["学号",*qids,"答对","已判","正确率","待复核"])
    for x in items:
        ws.append([x["student_id"],*["对" if matrix[x["student_id"]].get(q)==1 else "错" if matrix[x["student_id"]].get(q)==0 else "待判" for q in qids],x["objective_correct"],x["objective_total"],x["accuracy"],x["needs_review"]])
    ws2=wb.create_sheet("汇总")
    for k,v in summary.items(): ws2.append([k,v])
    for row in common: ws2.append([row["question_id"],row["wrong_count"],row["rate"]])
    wb.save(os.path.join(_dir(),name)); return name

def _grade_batch_sync(sid_col,qid_cols,rows,submit_to_diagnosis,progress_cb=None,session_id=None,request=None):
    students=[]; matrix={}; wrong={}; skipped=0
    for i,row in enumerate(rows):
        sid=str(row.get(sid_col,"")).strip(); answers={q:str(row.get(q,"") or "").strip() for q in qid_cols}
        if not sid or not answers: skipped+=1; continue
        r=_grade_one(sid,answers,submit_to_diagnosis,session_id,request); results=r["objective"]["results"]; judged=[x for x in results if x["correct"] is not None]; correct=sum(x["correct"]==1 for x in judged)
        matrix[sid]={x["question_id"]:x["correct"] for x in results};
        for x in results:
            if x["correct"]==0: wrong[x["question_id"]]=wrong.get(x["question_id"],0)+1
        students.append({"student_id":sid,"objective_correct":correct,"objective_total":len(judged),"accuracy":correct/len(judged) if judged else None,"needs_review":len(r["needs_review"]),"merged_to_diagnosis":r["merged_to_diagnosis"]})
        if progress_cb: progress_cb(i+1,len(rows))
    acc=[x["accuracy"] for x in students if x["accuracy"] is not None]; summary={"total_students":len(students),"skipped_rows":skipped,"avg_accuracy":round(sum(acc)/len(acc),4) if acc else None,"needs_review_total":sum(x["needs_review"] for x in students),"students_with_pending":sum(bool(x["needs_review"]) for x in students),"provisional":any(x["needs_review"] for x in students)}
    common=[{"question_id":q,"wrong_count":n,"rate":round(n/len(students),4) if students else 0} for q,n in sorted(wrong.items(),key=lambda x:-x[1])[:10]]
    try: excel=_build_class_excel(students,summary,common,qid_cols,matrix); err=None
    except Exception as e: excel=None; err=str(e)
    return {"session_id":session_id,"graded":len(students),"skipped":skipped,"per_student":students,"class_summary":summary,"common_wrong":common,"common_pending":[],"excel_file":excel,"excel_error":err}

def _run_grade_batch_job(job_id,sid,qids,rows,merge,session_id=None,request=None):
    jobs=request.app.state._grade_jobs if request else _server("_grade_jobs",{}); lock=request.app.state._grade_jobs_lock if request else _server("_grade_jobs_lock")
    def up(**kw):
        with lock: jobs[job_id].update(kw)
    try:
        up(status="running")
        result=_grade_batch_sync(sid,qids,rows,merge,lambda d,t:up(done=d,total=t),session_id,request)
        if request is not None and result.get('excel_file'):
            from utils.report_access import register_report
            result['download_url'] = register_report(request, _dir(), result['excel_file'],
                [row['student_id'] for row in result['per_student']], session_id)
        up(status="done",finished=True,result=result,done=len(rows),total=len(rows))
    except Exception as e: up(status="failed",finished=True,error=str(e))
def _grade_job_update(job_id,**fields): pass
def _gen_grade_report_html(report):
    rows = []
    for item in report.get('objective', {}).get('results', []):
        verdict = '待判' if item.get('correct') is None else '正确' if item['correct'] else '错误'
        rows.append('<tr><td>%s</td><td>%s</td></tr>' % (_esc_html(item.get('question_id')), verdict))
    for group in ('programming', 'short_answer'):
        for item in report.get(group, []):
            grade = item.get('grade') or item
            label = '待人工复核' if grade.get('pending_review') or grade.get('pending') else '得分 %s' % _esc_html(grade.get('overall'))
            rows.append('<tr><td>%s</td><td>%s</td></tr>' % (_esc_html(item.get('question_id')), label))
    return ("<!doctype html><html lang='zh-CN'><meta charset='utf-8'><title>批改报告</title>"
            "<style>body{font-family:sans-serif;max-width:900px;margin:40px auto}td,th{padding:10px;border-bottom:1px solid #ddd}</style>"
            "<h1>批改报告：%s</h1><p>待复核题不会计入正式成绩。</p><table><tr><th>题号</th><th>判定</th></tr>%s</table></html>"
            % (_esc_html(report.get('student_id')), ''.join(rows)))

@router.get('/grade/download')
def download_report(request: Request, file: str, session_id: Optional[str] = None):
    from utils.report_access import authorized_report
    path = authorized_report(request, _dir(), file, session_id)
    return FileResponse(path, filename=path.name)

@router.get("/grade/status")
def status(request:Request):
    items = _visible_reviews(request)
    g=get_grader(request); return {"llm_available":g.llm.is_available(),"rubric":rubric_stats(),"rubric_source":rubric_stats().get("source"),"exam_bank":exam_bank.exam_bank_stats(),"review":_review_stats(items)}
@router.get("/grade/bank")
def bank(): return {"questions":[{k:v for k,v in q.items() if k not in {"answer","reference_answer","test_cases"}} for q in exam_bank.get_exam_questions()],"stats":exam_bank.exam_bank_stats()}
@router.get("/grade/rubric")
def rubric(): return {"dimensions":[d.__dict__ for d in all_dimensions()],"stats":rubric_stats()}
@router.get("/grade/rubric/stats")
def rubric_stat(): return rubric_stats()
@router.get("/grade/class-code-failures")
def class_code_failures(request:Request,session_id:Optional[str]=None):
    require_teacher(request)
    store=get_grade_store(request)
    if session_id is not None:
        from api.routers.exam import _require_session_teacher
        _require_session_teacher(request, session_id)
    if not hasattr(store,"class_code_failure_stats"):
        return {"evaluated_programs":0,"failure_types":{}}
    if hasattr(store, "list_all"):
        allowed = [sid for sid in store.list_all() if _can_read_student(request, sid)]
        return store.class_code_failure_stats(student_ids=allowed, session_id=session_id)
    return {"evaluated_programs":0,"failure_types":{}}
@router.post("/grade/exam")
def grade(p:GradeRequest,request:Request):
    require_teacher(request)
    if p.session_id is not None:
        from api.routers.exam import _require_session_teacher
        _require_session_teacher(request, p.session_id)
    student_id = p.student_id.strip()
    if not student_id: raise HTTPException(400, "学号不能为空")
    parse_student_id(student_id)
    require_student_or_teacher(request, student_id)
    return _grade_one(student_id,p.answers,p.submit_to_diagnosis,p.session_id,request)
@router.post("/grade/batch")
async def batch(request:Request,file:UploadFile=File(...),submit_to_diagnosis:bool=Form(False),session_id:Optional[str]=Form(None),first_only:bool=Form(False)):
    claims = require_teacher(request)
    if session_id is not None:
        from api.routers.exam import _require_session_teacher
        _require_session_teacher(request, session_id)
    content = await file.read(10 * 1024 * 1024 + 1)
    if len(content) > 10 * 1024 * 1024: raise HTTPException(413, "CSV 文件不能超过 10 MB")
    try: sid,qids,rows=_parse_batch_csv(content.decode("utf-8-sig"))
    except UnicodeDecodeError: raise HTTPException(400,"CSV 必须使用 UTF-8 编码")
    if first_only: rows = rows[:1]
    if len(rows) > 5000: raise HTTPException(400, "单次最多批改 5000 名学生")
    unknown = [qid for qid in qids if get_grader(request).lookup(qid) is None]
    if unknown: raise HTTPException(400, "题号不存在：" + "、".join(unknown[:10]))
    for row in rows: require_student_or_teacher(request, row[sid])
    jid=uuid.uuid4().hex[:16]
    with request.app.state._grade_jobs_lock: request.app.state._grade_jobs[jid]={"job_id":jid,"owner_id":claims.get("sub"),"status":"queued","finished":False,"done":0,"total":len(rows),"result":None,"error":None}
    threading.Thread(target=_run_grade_batch_job,args=(jid,sid,qids,rows,submit_to_diagnosis,session_id,request),daemon=True).start(); return {"job_id":jid,"status":"queued","total":len(rows)}
@router.get("/grade/batch/status/{job_id}")
def batch_status(job_id:str,request:Request):
    claims = require_teacher(request)
    with request.app.state._grade_jobs_lock: job=request.app.state._grade_jobs.get(job_id)
    if not job: raise HTTPException(404,"批改任务不存在")
    if claims.get("role") not in {"admin", "demo"} and job.get("owner_id") != claims.get("sub"):
        raise HTTPException(404,"批改任务不存在")
    return {key: value for key, value in job.items() if key != "owner_id"}
@router.get("/grade/report/{student_id}")
def report(student_id:str,request:Request,session_id:Optional[str]=None,fmt:Optional[str]=Query(None)):
    require_student_or_teacher(request, student_id)
    entry=get_grade_store(request).get_exam(student_id,session_id)
    if not entry and hasattr(get_grade_store(request), 'list_student_sessions'):
        entries=get_grade_store(request).list_student_sessions(student_id)
        entry=next((row for row in entries if session_id is None or row.get('session_id') == session_id),None)
    if not entry: raise HTTPException(404,"该学生暂无批改记录")
    _require_entry_read(request, entry)
    obj=entry.get("objective",{}).get("results",[]); prog=entry.get("programming",[]); short=entry.get("short_answer",[])
    vals=[(float(x.get("score") or 0),float(x.get("max_score") or 1)) for x in obj]+[(float(x.get("overall") or 0)*float(x.get("max_score") or 1),float(x.get("max_score") or 1)) for x in prog+short]
    total,maximum=sum(x[0] for x in vals),sum(x[1] for x in vals)
    weak=[]
    for kp,v in entry.get("kp_mastery",{}).items():
        score=float(v.get("score",0));
        if score<.6: weak.append({"kp_id":int(kp),"kp_name":request.app.state.kg.get_kp_name(int(kp)),"score":round(score,4)})
    out={"student_id":student_id,"generated_at":entry.get("timestamp"),"total_score":round(total,4),"max_score":round(maximum,4),"accuracy":round(total/maximum,4) if maximum else None,"objective":{"correct":sum(x.get("correct")==1 for x in obj),"count":len(obj)},"programming":{"count":len(prog),"scored":sum(x.get("overall") is not None for x in prog),"score":None,"items":[{"question_id":x.get("question_id"),"sandbox":x.get("sandbox",{})} for x in prog]},"short_answer":{"count":len(short),"scored":sum(x.get("overall") is not None for x in short),"score":None},"needs_review":entry.get("needs_review",[]),"pending_total":len(entry.get("needs_review",[])),"provisional":bool(entry.get("needs_review")),"weak_kps":sorted(weak,key=lambda x:x["score"])}
    if fmt=="html":
        from utils.report_access import register_report
        name=f"grade_report_{_safe_filename(student_id)}_{datetime.now():%Y%m%d_%H%M%S_%f}.html"
        path=os.path.join(_dir(),name)
        with open(path,'w',encoding='utf-8') as output: output.write(_gen_grade_report_html(entry))
        url = register_report(request, _dir(), name, [student_id], session_id)
        return {"html_path":path, 'download_url':url}
    return out
@router.get("/review/queue")
def review_queue_list(request:Request,status:Optional[str]=None,student_id:Optional[str]=None,session_id:Optional[str]=None):
    items = _visible_reviews(request, status, student_id, session_id)
    stats = _review_stats(_visible_reviews(request, None, student_id, session_id))
    return {"items": items, "stats": stats}
@router.post("/review/decide")
def review_decide(p:ReviewRequest,request:Request):
    claims = require_teacher(request)
    if p.verdict=="partial" and p.score is None: raise HTTPException(400,"部分正确必须提供得分")
    # 检查、成绩回写和队列裁决共用锁，避免两个 API 请求互相覆盖裁决。
    with _review_decision_lock, _backend_review_lock(request, p.item_id):
        backend = request.app.state.review_queue
        current = next((x for x in backend.list_items() if x.get("id") == p.item_id), None)
        if not current: raise HTTPException(404,"复核项不存在")
        require_student_or_teacher(request, current["student_id"])
        if current.get("status") != "pending": raise HTTPException(409, "该题已完成复核，请刷新结果")
        store = get_grade_store(request)
        entry = store.get_exam_exact(current["student_id"], current.get("session_id"))
        if not entry: raise HTTPException(409, "原批改记录不存在，无法回写成绩")
        _require_entry_read(request, entry)
        question = (entry.get("question_snapshots") or {}).get(current["question_id"]) or get_grader(request).lookup(current["question_id"])
        if not question: raise HTTPException(409, "试题和评分依据不存在，无法完成复核")
        reviewer = claims.get("sub") or p.reviewer
        try:
            updated = store.apply_review_decision(current["student_id"], current["question_id"],
                                                  p.verdict, p.score, current.get("session_id"))
        except Exception as exc:
            raise HTTPException(503, "成绩保存失败，复核项仍待处理，请稍后重试") from exc
        if not updated:
            raise HTTPException(409, "原题未成功回写，复核项仍待处理，请核对原答卷")
        _mark_diagnosis_pending(request)
        try:
            item = backend.decide(p.item_id, p.verdict, p.score, reviewer, p.comment)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        except Exception as exc:
            raise HTTPException(503, "成绩已保存，复核队列保存失败，复核项仍待处理，请重试完成裁决") from exc
        if not item:
            raise HTTPException(409, "成绩已保存，但复核项不存在，请刷新队列")
        merged, reason = False, None
        if p.merge_to_diagnosis:
            ratio = 1.0 if p.verdict == "correct" else 0.0 if p.verdict == "wrong" else p.score
            try:
                merged, reason = _merge_record(request, {"student_raw_id": item["student_id"], "question_raw_id": item["question_id"],
                                                        "kp_ids": collect_question_kps(question), "correct": int(ratio >= .6),
                                                        'kp_scores': {k:ratio for k in collect_question_kps(question)}}, item.get('session_id'))
            except HTTPException as exc:
                reason = str(exc.detail)
            except Exception:
                reason = "复核和成绩已保存，诊断证据更新失败，请联系管理员重新同步模型证据"
        return {"item":item,"grade_updated":updated,"merged_to_diagnosis":int(merged),"diagnosis_merge_skipped_reason":reason}
