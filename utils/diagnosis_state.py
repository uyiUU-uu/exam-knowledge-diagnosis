"""Versioned diagnosis bundles. A single atomic manifest activates a complete bundle."""
from pathlib import Path
import hashlib
import json
import os
from datetime import datetime

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / 'data'


def atomic_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(temporary, path)


def fingerprint(payload):
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                   separators=(',', ':')).encode('utf-8')).hexdigest()


def pending_payload(proc, metadata):
    payload = proc.to_dict()
    payload['_base_model_version'] = (metadata or {}).get('version', 'legacy-unversioned')
    return payload


def active_bundle(data_dir=None):
    base = Path(data_dir or DATA_DIR).resolve()
    manifest = base / 'diagnosis_active.json'
    if not manifest.exists():
        return None
    meta = json.loads(manifest.read_text(encoding='utf-8'))
    directory = (base / 'diagnosis_versions' / meta['version']).resolve()
    if directory.parent != (base / 'diagnosis_versions').resolve():
        raise ValueError('Invalid diagnosis bundle version')
    for name in ('dataset.json', 'kg.json', 'model.pth', 'training_report.json'):
        if not (directory / name).is_file():
            raise ValueError('Incomplete diagnosis bundle: ' + name)
    return directory, meta


def publish_bundle(data_dir, version, proc, kg, model, report):
    import torch
    base = Path(data_dir)
    directory = base / 'diagnosis_versions' / version
    directory.mkdir(parents=True, exist_ok=False)
    dataset = proc.to_dict()
    config = {'num_students': len(proc.student_map), 'num_kp': kg.max_id,
              'num_questions': model.num_questions, 'embed_dim': model.embed_dim,
              'dropout': model.dropout.p, 'question_aggregation': model.question_aggregation,
              'use_knowledge_attention': model.use_knowledge_attention}
    metadata = {'version': version, 'trained_at': datetime.now().isoformat(timespec='seconds'),
                'record_count': len(proc.records), 'data_revision': fingerprint(dataset),
                'graph_revision': fingerprint(kg.to_dict()), 'source_type': proc.source_type,
                'model_config': config, 'stale': False, 'ready': True}
    atomic_json(directory / 'dataset.json', dataset)
    kg.save_to_file(str(directory / 'kg.json'))
    torch.save({'state_dict': model.state_dict(), **metadata,
                'student_map': proc.student_map, 'question_map': proc.question_map}, directory / 'model.pth')
    atomic_json(directory / 'training_report.json', report)
    # Activation is deliberately last. Failed writes leave the old manifest usable.
    atomic_json(base / 'diagnosis_active.json', metadata)
    return metadata


def model_metadata(request):
    meta = dict(getattr(request.app.state, 'model_metadata', {}) or {})
    proc = getattr(request.app.state, 'data_processor', None)
    meta.setdefault('ready', getattr(request.app.state, 'model_ready', True))
    meta.setdefault('version', 'legacy-unversioned')
    meta.setdefault('trained_at', None)
    meta.setdefault('record_count', None)
    meta.setdefault('source_type', 'unverified')
    meta['current_record_count'] = len(proc.records) if proc is not None else 0
    meta['stale'] = bool(meta.get('stale') or (meta.get('record_count') is not None and
                         meta['record_count'] != meta['current_record_count']))
    meta['update_pending'] = bool(getattr(request.app.state, 'model_update_pending', False))
    meta['pending_persistence'] = bool(getattr(request.app.state, 'pending_dirty', False))
    meta['practice_evidence_pending'] = getattr(request.app.state, 'practice_evidence_pending', 0)
    return meta


def require_ready(request):
    from fastapi import HTTPException
    if getattr(request.app.state, 'model_ready', True) is False:
        raise HTTPException(503, '诊断模型正在训练，评分与考试记录仍可使用')


def internal_student_id(request, raw):
    from utils.student_id import resolve_raw_student_id
    from fastapi import HTTPException
    proc = request.app.state.data_processor
    key = resolve_raw_student_id(raw, proc)
    if key is None:
        raise HTTPException(404, '该学生尚未纳入诊断模型')
    internal = proc.student_map[key]
    model = getattr(request.app.state, 'model', None)
    embedding = getattr(model, 'student_embedding', None)
    if embedding is not None and internal >= embedding.num_embeddings:
        raise HTTPException(409, '该学生的新证据已记录，需重新训练后才能进行模型诊断')
    return internal
