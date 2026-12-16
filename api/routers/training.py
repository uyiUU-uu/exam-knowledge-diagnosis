"""
训练/上传/图谱重建路由：
- /api/upload（教师导入成绩 → 草稿）
- /api/uploads、/api/uploads/{draft_id}/publish（管理员审核后发布）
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
from api.security import require_admin, require_teacher
from utils import upload_drafts
from utils.diagnosis_state import atomic_json, fingerprint, publish_bundle, model_metadata

router = APIRouter(prefix="/api", tags=["Training & Upload"])


# 依赖：从 app.state 获取共享状态
def get_kg(request: Request):
    return request.app.state.kg


def get_data_processor(request: Request):
    return request.app.state.data_processor


def get_device(request: Request):
    return request.app.state.device


def _data_dir(request: Request) -> str:
    """诊断数据根目录：版本包、训练工作区与导入草稿都落在这里。"""
    return getattr(request.app.state, 'diagnosis_data_dir',
                   os.path.join(os.path.dirname(__file__), '..', '..', 'data'))


def _training_state_field(request: Request, name: str) -> str:
    """使用服务端私有字段，同时兼容只有公开字段的历史应用；字段是否存在很关键。"""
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
    # 既有别名不能失效，但生产环境也无需新增公开字段：
    # 读写共用同一个权威字段。
    if field == "_current_job_id" and hasattr(request.app.state, "current_job_id"):
        request.app.state.current_job_id = value


# ==================== 后台训练任务状态 ====================

@router.get("/training-status/{job_id}")
def get_training_status(job_id: str = Path(...), request: Request = None):
    """查询后台训练进度（教师/管理员均可查看，不指定 job_id 时返回当前任务）"""
    require_teacher(request)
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
    """拒绝无法从已发布诊断版本中恢复的知识图谱。"""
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


def _train_model_and_swap(request: Request, job_id: str, proc, kg_override=None, version_meta=None):
    """训练独立快照，并把数据集、图谱与权重作为一个版本整体激活。"""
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
            metadata = publish_bundle(data_dir,job_id,proc,graph,model,report,
                                      version_meta=version_meta)
            request.app.state.model = model.to(device)
            request.app.state.kg = graph
            request.app.state.data_processor = proc
            request.app.state.model_metadata = metadata
            request.app.state.model_ready = True
            request.app.state.model_update_pending = False
            request.app.state.practice_evidence_pending = 0
            request.app.state.pending_dirty = False
            try:
                if pending.is_file(): pending.unlink()
            except OSError as exc:
                # 清单已激活该版本；旧的待发布快照携带其基线版本，重启时直接忽略。
                # 因此无需在启动时重新校验旧快照。
                job['cleanup_warning'] = '旧待训练文件暂未清理：' + str(exc)
        job.update(status='finished',finished=True,progress_pct=100.0,
                   evaluation=evaluation,model_metadata=metadata)
    except Exception as exc:
        job.update(status='failed',finished=True,error=str(exc))


def _inherited_version_meta(request: Request) -> dict:
    """重建/重训时沿用当前版本的归属，避免教师失去自己数据集的查看权。"""
    current = getattr(request.app.state, 'model_metadata', {}) or {}
    return {key: current[key] for key in ('teacher_id', 'class_id') if current.get(key)}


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
        version_meta = _inherited_version_meta(request)
    threading.Thread(target=_train_model_and_swap,args=(request,job_id,proc,graph),
                     kwargs={'version_meta': version_meta}, daemon=True).start()
    return job_id


# ==================== 导入成绩单（草稿） ====================

@router.post("/upload")
async def upload_excel(file: UploadFile = File(...), request: Request = None):
    """上传Excel/CSV成绩单 → 只解析校验并保存为草稿，不训练、不切换诊断版本"""
    claims = require_teacher(request)
    if not (file.filename or '').lower().endswith(('.xlsx', '.csv')):
        raise HTTPException(status_code=400, detail="请上传Excel或CSV文件")

    kg = get_kg(request)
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
            # 保存草稿前先校验同一条按学生分组的切分协议，
            # 审核发布时不会再因数据不足而失败。
            # 同一道题的重复作答只算一个独立样本。
            new_processor.train_val_test_split()
        except ValueError as exc:
            raise HTTPException(400, "数据不足以进行独立训练评估：" + str(exc)) from exc
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"文件解析失败: {str(e)}")

    draft = upload_drafts.create_draft(
        _data_dir(request), new_processor, filename=file.filename,
        owner=str(claims.get('sub') or claims.get('role') or ''),
        warnings=warnings, graph_revision=fingerprint(kg.to_dict()))
    return {
        "draft_id": draft['draft_id'],
        "status": draft['status'],
        "message": f"已保存导入草稿：{draft['total_records']} 条记录，"
                   f"{draft['total_students']} 名学生；管理员审核发布后才会训练并切换诊断版本",
        "total_records": draft['total_records'],
        "total_students": draft['total_students'],
        "warnings": draft['warnings'],
    }


# ==================== 草稿列表与审核发布 ====================

def _is_admin(claims) -> bool:
    """demo 是本地无认证演示角色，与管理员同权。"""
    return claims.get('role') in {'admin', 'demo'}


@router.get("/uploads")
def list_uploads(request: Request):
    """教师看自己导入的草稿，管理员看全部草稿。"""
    claims = require_teacher(request)
    can_publish = _is_admin(claims)
    owner = None if can_publish else str(claims.get('sub') or '')
    rows = upload_drafts.list_drafts(_data_dir(request), owner=owner)
    return {"can_publish": can_publish, "uploads": rows}


@router.get("/uploads/{draft_id}")
def get_upload(draft_id: str, request: Request):
    claims = require_teacher(request)
    try:
        meta = upload_drafts.read_draft(_data_dir(request), draft_id)
    except FileNotFoundError:
        raise HTTPException(404, '草稿不存在')
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if not _is_admin(claims) and str(meta.get('owner')) != str(claims.get('sub') or ''):
        raise HTTPException(403, '只能查看自己导入的草稿')
    return meta


@router.post("/uploads/{draft_id}/publish")
def publish_upload(draft_id: str, request: Request):
    """管理员审核草稿 → 后台训练 → 校验图谱 → 切换诊断版本。"""
    claims = require_admin(request)
    data_dir = _data_dir(request)
    try:
        meta = upload_drafts.read_draft(data_dir, draft_id)
    except FileNotFoundError:
        raise HTTPException(404, '草稿不存在')
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if meta.get('status') == upload_drafts.STATUS_PUBLISHED:
        raise HTTPException(409, '该草稿已发布为诊断版本，请勿重复发布')
    if meta.get('status') == upload_drafts.STATUS_PUBLISHING:
        raise HTTPException(409, '该草稿正在发布中，请等待训练完成')
    try:
        proc = upload_drafts.load_draft_processor(data_dir, draft_id)
    except (OSError, ValueError) as exc:
        raise HTTPException(400, '草稿数据无法恢复：' + str(exc))

    graph = copy.deepcopy(get_kg(request))
    unknown = sorted({k for record in proc.records for k in record.kp_ids if k not in graph.nodes})
    if unknown:
        raise HTTPException(400, '草稿引用的知识点已不在当前图谱中，请重新导入：'
                            + '、'.join(str(kp) for kp in unknown[:5]))
    proc.num_kp = graph.max_id
    try:
        proc.train_val_test_split()
    except ValueError as exc:
        raise HTTPException(400, '草稿数据不足以进行独立训练评估：' + str(exc)) from exc

    training_jobs = get_training_jobs(request)
    with get_train_lock(request):
        current = get_current_job_id(request)
        if current and training_jobs.get(current, {}).get('status') == 'training':
            raise HTTPException(409, '已有训练任务正在进行，请稍后再试')
        job_id = _start_job(request, f'发布草稿{draft_id}（{len(proc.records)}条记录）',
                            len(proc.records), len(proc.student_map))
        training_jobs[job_id]['draft_id'] = draft_id
        training_jobs[job_id]['source_revision'] = getattr(request.app.state, '_data_mutation_revision', 0)
        set_current_job_id(request, job_id)
        try:
            upload_drafts.update_draft(data_dir, draft_id, status=upload_drafts.STATUS_PUBLISHING,
                                       job_id=job_id, error=None,
                                       published_by=str(claims.get('sub') or claims.get('role') or ''))
        except (OSError, ValueError) as exc:
            training_jobs[job_id]['draft_status_warning'] = '草稿状态未更新：' + str(exc)

    threading.Thread(target=_train_draft_and_record, args=(request, job_id, proc, draft_id),
                     daemon=True).start()
    return {
        "draft_id": draft_id,
        "job_id": job_id,
        "status": upload_drafts.STATUS_PUBLISHING,
        "message": f"已开始训练并发布：{len(proc.records)} 条记录，{len(proc.student_map)} 名学生",
    }


def _draft_version_meta(request: Request, draft_id: str) -> dict:
    """把草稿的导入者写进版本元数据，教师据此看到自己数据集的完整名单。"""
    from api.routers.auth import teacher_class_id
    meta = {'draft_id': draft_id}
    try:
        draft = upload_drafts.read_draft(_data_dir(request), draft_id)
    except (OSError, ValueError):
        return meta
    owner = str(draft.get('owner') or '')
    if draft.get('published_by'):
        meta['published_by'] = str(draft['published_by'])
    if owner:
        meta['teacher_id'] = owner
        class_id = teacher_class_id(owner)
        if class_id:
            meta['class_id'] = class_id
    return meta


def _train_draft_and_record(request: Request, job_id: str, proc, draft_id: str):
    """训练结束后把草稿状态同步为已发布或失败，便于教师回看审核结果。"""
    _train_model_and_swap(request, job_id, proc, version_meta=_draft_version_meta(request, draft_id))
    job = get_training_jobs(request).get(job_id) or {}
    status = upload_drafts.STATUS_PUBLISHED if job.get('status') == 'finished' else upload_drafts.STATUS_FAILED
    try:
        upload_drafts.update_draft(
            _data_dir(request), draft_id, status=status,
            published_at=datetime.now().isoformat(timespec='seconds'),
            model_version=(job.get('model_metadata') or {}).get('version'),
            error=job.get('error'))
    except (OSError, ValueError) as exc:
        job['draft_status_warning'] = '草稿状态未更新：' + str(exc)
