"""Persist report ownership next to generated artifacts; never accept arbitrary paths."""
import json
from pathlib import Path
from fastapi import HTTPException
from api.security import require_authenticated, require_student_or_teacher, same_student_id
from utils.diagnosis_state import atomic_json


def register_report(request, directory, filename, student_ids, session_id=None):
    claims = require_authenticated(request)
    path = Path(directory).resolve() / filename
    if path.parent != Path(directory).resolve():
        raise ValueError('Report must be inside the report directory')
    atomic_json(path.with_name(path.name + '.access.json'), {
        'owner_id': claims.get('sub'), 'student_ids': list(map(str, student_ids)),
        'session_id': session_id,
    })
    return '/api/grade/download?file=' + __import__('urllib.parse', fromlist=['quote']).quote(filename)


def authorized_report(request, directory, filename, session_id=None):
    claims = require_authenticated(request)
    base = Path(directory).resolve()
    if not filename or filename != Path(filename).name or '/' in filename or '\\' in filename:
        raise HTTPException(400, '报告文件名无效')
    path = (base / filename).resolve()
    if path.parent != base or path.suffix.lower() not in {'.html', '.xlsx', '.csv'} or not path.is_file():
        raise HTTPException(404, '报告不存在')
    access = path.with_name(path.name + '.access.json')
    if not access.is_file():
        if claims.get('role') not in {'admin', 'demo'}:
            raise HTTPException(404, '报告不存在')
        return path
    metadata = json.loads(access.read_text(encoding='utf-8'))
    if session_id is not None and metadata.get('session_id') != session_id:
        raise HTTPException(404, '报告不存在')
    role = claims.get('role')
    students = metadata.get('student_ids') or []
    if role == 'teacher' and str(metadata.get('owner_id')) != str(claims.get('sub')):
        raise HTTPException(404, '报告不存在')
    if role == 'student' and (len(students) != 1 or not same_student_id(students[0], claims.get('sub'))):
        raise HTTPException(404, '报告不存在')
    for student in students:
        require_student_or_teacher(request, student)
    return path
