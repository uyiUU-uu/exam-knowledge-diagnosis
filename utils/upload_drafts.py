"""教师导入的成绩草稿：先落盘复核，管理员发布后才训练并切换诊断版本。

草稿只写入 ``data/upload_drafts/<draft_id>/``（dataset.json + draft.json），
不进入 ``diagnosis_versions``，因此审核前不影响任何学生数据。
"""
from datetime import datetime
from pathlib import Path
import json
import secrets

from data.data_processor import DataProcessor
from utils.diagnosis_state import atomic_json

DRAFT_ROOT = 'upload_drafts'
STATUS_DRAFT = 'draft'
STATUS_PUBLISHING = 'publishing'
STATUS_PUBLISHED = 'published'
STATUS_FAILED = 'failed'


def drafts_root(data_dir):
    return Path(data_dir) / DRAFT_ROOT


def draft_dir(data_dir, draft_id):
    """只接受 12 位十六进制编号，防止路径穿越。"""
    if not isinstance(draft_id, str) or len(draft_id) != 12 or any(ch not in '0123456789abcdef' for ch in draft_id):
        raise ValueError('草稿编号无效')
    return drafts_root(data_dir) / draft_id


def create_draft(data_dir, proc, *, filename, owner, warnings=(), graph_revision=None):
    """保存一份未审核的成绩草稿，返回草稿清单。"""
    root = drafts_root(data_dir)
    root.mkdir(parents=True, exist_ok=True)
    draft_id = secrets.token_hex(6)
    directory = draft_dir(data_dir, draft_id)
    directory.mkdir()
    atomic_json(directory / 'dataset.json', proc.to_dict())
    meta = {
        'draft_id': draft_id,
        'filename': str(filename or ''),
        'owner': str(owner or ''),
        'created_at': datetime.now().isoformat(timespec='seconds'),
        'status': STATUS_DRAFT,
        'source_type': proc.source_type,
        'total_records': len(proc.records),
        'total_students': len(proc.student_map),
        'total_questions': len(proc.question_map),
        'warnings': list(warnings),
        'graph_revision': graph_revision,
        'job_id': None,
        'published_by': None,
        'published_at': None,
        'model_version': None,
        'error': None,
    }
    atomic_json(directory / 'draft.json', meta)
    return meta


def read_draft(data_dir, draft_id):
    """读取草稿清单；不存在时抛 FileNotFoundError，内容异常时抛 ValueError。"""
    manifest = draft_dir(data_dir, draft_id) / 'draft.json'
    if not manifest.is_file():
        raise FileNotFoundError('草稿不存在')
    meta = json.loads(manifest.read_text(encoding='utf-8'))
    if not isinstance(meta, dict) or meta.get('draft_id') != draft_id:
        raise ValueError('草稿清单与编号不一致')
    return meta


def update_draft(data_dir, draft_id, **fields):
    meta = read_draft(data_dir, draft_id)
    meta.update(fields)
    atomic_json(draft_dir(data_dir, draft_id) / 'draft.json', meta)
    return meta


def load_draft_processor(data_dir, draft_id):
    """从草稿还原数据处理器；审核发布时才调用。"""
    directory = draft_dir(data_dir, draft_id)
    payload = json.loads((directory / 'dataset.json').read_text(encoding='utf-8'))
    return DataProcessor.from_dict(payload)


def list_drafts(data_dir, owner=None):
    """按创建时间倒序列出草稿；owner 为 None 时返回全部（管理员视角）。"""
    root = drafts_root(data_dir)
    if not root.is_dir():
        return []
    rows = []
    for manifest in root.glob('*/draft.json'):
        try:
            meta = json.loads(manifest.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if not isinstance(meta, dict):
            continue
        if owner is not None and str(meta.get('owner')) != str(owner):
            continue
        rows.append(meta)
    rows.sort(key=lambda row: (str(row.get('created_at') or ''), str(row.get('draft_id') or '')), reverse=True)
    return rows
