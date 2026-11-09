"""
训练/上传/图谱重建路由：
- /api/upload
- /api/training-status/{job_id}
- /api/diagnose
"""

from typing import Optional
from fastapi import Request, APIRouter, Depends, Path, HTTPException, File, UploadFile, Body
from pydantic import BaseModel
import uuid
import threading
import shutil
import os
import copy
import json
import numpy as np
from datetime import datetime
from pathlib import Path as FilePath
from data.data_processor import DataProcessor
from api.security import require_admin
from utils.diagnosis_state import atomic_json, publish_bundle, model_metadata, require_ready
from api.routers.diagnosis import consistent_diagnosis

router = APIRouter(prefix="/api", tags=["Training & Upload"])


# 依赖：从 app.state 获取共享状态
def get_kg(request: Request):
    return request.app.state.kg


def get_model(request: Request):
    return request.app.state.model


def get_data_processor(request: Request):
    return request.app.state.data_processor


def get_device(request: Request):
    return request.app.state.device


def _training_state_field(request: Request, name: str) -> str:
    """Use the server's private fields, retaining legacy public-only apps.

    Presence matters: ``_current_job_id = None`` is a valid idle state, not a
    reason to pick an obsolete public alias. Do not create separate jobs/locks.
    """
    private_name = "_" + name
    return private_name if hasattr(request.app.state, private_name) else name


def get_train_lock(request: Request):
    return getattr(request.app.state, _training_state_field(request, "train_lock"))


def get_training_jobs(request: Request):
    return getattr(request.app.state, _training_state_field(request, "training_jobs"))


def get_current_job_id(request: Request):
    return getattr(request.app.state, _training_state_field(request, "current_job_id"))


def set_current_job_id(request: Request, value):
    field = _training_state_field(request, "current_job_id")
    setattr(request.app.state, field, value)
    # Existing aliases must not become stale, but production apps need no new
    # public field: the getter and setter share the same authoritative field.
    if field == "_current_job_id" and hasattr(request.app.state, "current_job_id"):
        request.app.state.current_job_id = value


# ==================== 后台训练任务状态 ====================

@router.get("/training-status/{job_id}")
def get_training_status(job_id: str = Path(...), request: Request = None):
    """查询后台训练进度（前端轮询用，不指定 job_id 时返回当前任务）"""
    require_admin(request)
    training_jobs = get_training_jobs(request)
    current_job_id = get_current_job_id(request)

    jid = job_id if job_id != "current" else current_job_id
    job = training_jobs.get(jid)
    if not job:
        if current_job_id:
            job = training_jobs.get(current_job_id)
        if not job:
            return {"status": "idle", "finished": True, "message": "暂无训练任务"}
    return job


# ==================== 后台训练工具函数 ====================

def _start_job(request: Request, reason: str, total_records: int = 0, total_students: int = 0) -> str:
    """登记一个后台任务，返回 job_id"""
    training_jobs = get_training_jobs(request)
    job_id = uuid.uuid4().hex[:12]
    training_jobs[job_id] = {
        "status": "training",
        "job_id": job_id,
        "reason": reason,
        "epoch": 0,
        "epochs": 100,
        "train_loss": None,
        "val_loss": None,
        "val_auc": None,
        "val_acc": None,
        "progress_pct": 0.0,
        "finished": False,
        "evaluation": None,
        "error": None,
        "total_records": total_records,
        "total_students": total_students,
    }
    return job_id


def _save_kg(request: Request):
    """持久化当前知识图谱"""
    kg = get_kg(request)
    try:
        kg.save_to_file(os.path.join(os.path.dirname(__file__), '..', '..', 'data', 'kg_state.json'))
    except Exception as e:
        print(f"[知识图谱] 持久化失败: {e}")


def _validate_training_graph(graph):
    """Reject graphs that cannot be restored from a published bundle."""
    if not graph.nodes:
        raise ValueError("知识图谱至少需要一个知识点")
    for node_id, node in graph.nodes.items():
        if type(node_id) is not int or node_id < 1 or node.id != node_id:
            raise ValueError("知识点编号必须是唯一正整数")
        if not np.isfinite(node.difficulty) or not 0 <= node.difficulty <= 1:
            raise ValueError("知识点难度必须位于0~1")
        prerequisites = node.prerequisites
        if len(set(prerequisites)) != len(prerequisites):
            raise ValueError("前置关系重复")
        if any(type(pre) is not int or pre not in graph.nodes or pre == node_id for pre in prerequisites):
            raise ValueError("前置关系引用未知节点或自身")
    if graph.max_id != max(graph.nodes) or graph.topological_sort(graph.get_all_kp_ids()) is None:
        raise ValueError("知识图谱编号或前置关系无效")


def _train_model_and_swap(request: Request, job_id: str, proc, kg_override=None):
    """Train an independent snapshot; activate dataset/graph/weights as one version."""
    from model.diagnosis_model import CognitiveDiagnosisModel
    from model.trainer import ModelTrainer
    from api.server import load_state_dict_compat
    jobs = get_training_jobs(request)
    job = jobs[job_id]
    graph = kg_override or copy.deepcopy(get_kg(request))
    device = get_device(request)
    data_dir = getattr(request.app.state, 'diagnosis_data_dir', os.path.join(os.path.dirname(__file__), '..', '..', 'data'))
    work = os.path.join(data_dir, 'diagnosis_work', job_id)
    try:
        _validate_training_graph(graph)
        os.makedirs(work, exist_ok=True)
        model = CognitiveDiagnosisModel(num_students=len(proc.student_map), num_kp=graph.max_id,
            embed_dim=64, adjacency_matrix=graph.adjacency_matrix, dropout=0.35,
            num_questions=len(proc.question_map))
        train, validation, test, _ = proc.train_val_test_split()
        job['split_sizes'] = {'train':len(train[0]), 'validation':len(validation[0]), 'test':len(test[0])}
        def on_epoch(info):
            job.update(info, progress_pct=round(info['epoch']/info['epochs']*100,1))
        path = os.path.join(work, 'best_model.pth')
        trainer = ModelTrainer(model, device=device, lr=0.001, weight_decay=1e-4)
        trainer.train(train, validation, epochs=int(os.environ.get('DIAGNOSIS_TRAIN_EPOCHS','100')),
                      batch_size=128, save_path=path, patience=15, on_epoch=on_epoch)
        if not load_state_dict_compat(model, path, len(proc.student_map), device):
            raise RuntimeError('最佳模型权重不可用，已保留旧诊断版本')
        model.eval()
        evaluation = trainer.evaluate_diagnosis_accuracy(test)
        report_path = os.path.join(work, 'training_report.json')
        trainer.save_training_report(evaluation, report_path)
        report = json.loads(FilePath(report_path).read_text(encoding='utf-8'))
        report.update(source_type=proc.source_type, split_sizes=job['split_sizes'],
                      split_protocol='student_question_grouped_known_students',
                      independent_test=True, real_classroom_validated=False)
        from utils.answer_baseline import evaluate_answer_baseline
        report['answer_prediction_baseline'] = evaluate_answer_baseline(train, test)
        with get_train_lock(request):
            _validate_training_graph(graph)
            if 'source_revision' in job and job['source_revision'] != getattr(request.app.state,'_data_mutation_revision',0):
                raise RuntimeError('训练期间新增诊断证据，已保留当前版本，请重新训练')
            pending = FilePath(data_dir) / 'diagnosis_pending.json'
            if pending.is_file():
                pending_value = json.loads(pending.read_text(encoding='utf-8'))
                if '_base_model_version' not in pending_value:
                    pending_value['_base_model_version'] = getattr(request.app.state, 'model_metadata', {}).get('version', 'legacy-unversioned')
                    atomic_json(pending, pending_value)
            metadata = publish_bundle(data_dir,job_id,proc,graph,model,report)
            request.app.state.model = model.to(device)
            request.app.state.kg = graph
            request.app.state.tutor_kg = graph
            request.app.state.data_processor = proc
            request.app.state.model_metadata = metadata
            request.app.state.model_ready = True
            request.app.state.model_update_pending = False
            request.app.state.practice_evidence_pending = 0
            request.app.state.pending_dirty = False
            try:
                if pending.is_file(): pending.unlink()
            except OSError as exc:
                # The manifest has already activated this version. Old pending
                # snapshots carry their base version and are ignored on restart.
                job['cleanup_warning'] = '旧待训练文件暂未清理：' + str(exc)
        job.update(status='finished',finished=True,progress_pct=100.0,
                   evaluation=evaluation,model_metadata=metadata)
    except Exception as exc:
        job.update(status='failed',finished=True,error=str(exc))


def _start_rebuild_job(request: Request, reason: str, candidate_kg=None, base_kg=None) -> str:
    jobs = get_training_jobs(request)
    with get_train_lock(request):
        if base_kg is not None and base_kg is not get_kg(request):
            raise HTTPException(409, '图谱版本已更新，请刷新后重新编辑')
        graph = copy.deepcopy(candidate_kg or get_kg(request))
        try:
            _validate_training_graph(graph)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        current = get_current_job_id(request)
        if current and jobs.get(current,{}).get('status') == 'training':
            raise HTTPException(409,'已有训练任务正在进行，请稍后再试')
        proc = copy.deepcopy(get_data_processor(request))
        proc.num_kp = graph.max_id
        proc.records = [r for r in proc.records if any(k in graph.nodes for k in r.kp_ids)]
        for record in proc.records:
            record.kp_ids = [k for k in record.kp_ids if k in graph.nodes]
            record.kp_scores = {k:v for k,v in (record.kp_scores or {}).items() if k in graph.nodes}
        from utils.grade_evidence import collect_grade_evidence
        evidence = collect_grade_evidence(proc, getattr(request.app.state, 'grade_store', None), graph)
        job_id = _start_job(request,reason,len(proc.records),len(proc.student_map))
        jobs[job_id]['grade_evidence'] = evidence
        jobs[job_id]['source_revision'] = getattr(request.app.state,'_data_mutation_revision',0)
        set_current_job_id(request,job_id)
    threading.Thread(target=_train_model_and_swap,args=(request,job_id,proc,graph),daemon=True).start()
    return job_id


# ==================== 上传成绩单 ====================

@router.post("/upload")
async def upload_excel(file: UploadFile = File(...), request: Request = None):
    """上传Excel成绩单 → 后台异步训练诊断模型，返回 job_id 供轮询进度"""
    require_admin(request)
    if not (file.filename or '').lower().endswith(('.xlsx', '.csv')):
        raise HTTPException(status_code=400, detail="请上传Excel或CSV文件")

    training_jobs = get_training_jobs(request)
    train_lock = get_train_lock(request)
    current_job_id = get_current_job_id(request)
    kg = get_kg(request)

    # 已有训练任务进行中，拒绝重复上传
    with train_lock:
        active = current_job_id and training_jobs.get(current_job_id, {}).get("status") == "training"
        if active:
            raise HTTPException(status_code=409,
                                detail=f"已有训练任务进行中（job_id={current_job_id}），请稍后再试")

    content = await file.read(10 * 1024 * 1024 + 1)
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(413, "导入文件不能超过10 MB")
    try:
        import pandas as pd
        import io
        if file.filename.lower().endswith('.csv'):
            df = pd.read_csv(io.BytesIO(content))
        else:
            df = pd.read_excel(io.BytesIO(content))

        # 统一校验
        from utils.data_validation import parse_kp_ids, validate_upload_df, _pick_column
        errors, warnings = validate_upload_df(
            df, kp_range=(1, kg.max_id))
        if errors:
            raise HTTPException(status_code=400,
                                detail=f"数据校验失败：{'；'.join(errors[:5])}")

        # 列名兼容映射
        sid_col = _pick_column(df, ['学号', 'student_id', '学生'])
        qid_col = _pick_column(df, ['题号', 'question_id', '题目'])
        kp_col = _pick_column(df, ['知识点', 'kp_ids', '知识点了'])
        correct_col = _pick_column(df, ['对错', 'correct', '结果', '是否答对'])

        # 同步阶段：仅解析数据并写入独立 DataProcessor（不训练）
        new_processor = DataProcessor(num_kp=kg.max_id)
        new_processor.source_type = 'uploaded_unverified'
        for idx, row in df.iterrows():
            kp_ids = parse_kp_ids(row.get(kp_col))
            if not kp_ids:
                continue
            if any(k not in kg.nodes for k in kp_ids):
                raise HTTPException(400, f'第{idx+2}行引用已删除知识点')
            correct = int(row.get(correct_col, 0))
            new_processor.add_record(
                str(row.get(sid_col, "")),
                str(row.get(qid_col, idx)),
                kp_ids,
                correct
            )
        if len(new_processor.records) == 0:
            raise HTTPException(status_code=400, detail="未解析到任何有效答题记录")
        try:
            # Verify the same grouped protocol before claiming a worker started.
            # Repeated answers to one question are one independent pair.
            new_processor.train_val_test_split()
        except ValueError as exc:
            raise HTTPException(400, "数据不足以进行独立训练评估：" + str(exc)) from exc
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"文件解析失败: {str(e)}")

    # Reserve the job under the same lock used by graph rebuilds.
    with train_lock:
        current = get_current_job_id(request)
        if current and training_jobs.get(current,{}).get('status') == 'training':
            raise HTTPException(409,'已有训练任务正在进行，请稍后再试')
        job_id = _start_job(request,f'导入{len(new_processor.records)}条记录',
                           len(new_processor.records),len(new_processor.student_map))
        training_jobs[job_id]['source_revision'] = getattr(request.app.state, '_data_mutation_revision', 0)
        set_current_job_id(request,job_id)

    threading.Thread(target=_train_model_and_swap, args=(request, job_id, new_processor),
                     daemon=True).start()

    return {
        "job_id": job_id,
        "status": "training",
        "message": f"成功导入 {len(new_processor.records)} 条记录，"
                   f"学生 {len(new_processor.student_map)} 人，后台训练已启动",
        "total_records": len(new_processor.records),
        "total_students": len(new_processor.student_map),
    }


# ==================== 手动触发诊断 ====================

@router.post("/diagnose")
@consistent_diagnosis
def run_diagnosis(request: Request = None):
    """手动触发重新诊断"""
    require_admin(request)
    require_ready(request)
    data_processor = get_data_processor(request)
    model = get_model(request)
    kg = get_kg(request)
    device = get_device(request)

    if not data_processor or len(data_processor.records) == 0:
        return {"message": "请先上传成绩数据"}
    all_kp_ids = kg.get_all_kp_ids()
    all_student_ids = data_processor.get_all_student_ids()

    results, pending_students = {}, []
    embedding = getattr(model, 'student_embedding', None)
    for sid in all_student_ids:
        if embedding is not None and sid >= embedding.num_embeddings:
            pending_students.append(sid)
            continue
        mastery = model.get_student_mastery(sid, all_kp_ids, device)
        results[sid] = {
            "average_mastery": round(float(np.mean(mastery)), 4),
            "weak_count": int(sum(1 for m in mastery if m < 0.4)),
        }

    return {
        "message": "诊断完成",
        "total_students": len(results),
        "results": results,
        'pending_student_ids': pending_students,
        "model_metadata": model_metadata(request),
    }


@router.post('/model/retrain')
def retrain_model(request: Request):
    require_admin(request)
    job_id = _start_rebuild_job(request,'管理员更新模型诊断')
    return {'job_id':job_id,'status':'training','model_metadata':model_metadata(request)}
