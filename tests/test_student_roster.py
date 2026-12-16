"""名单以数据集为准：版本归属、教师可见范围、注册状态标注与班级统计计数。"""
import json
import threading
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from api.routers import auth, diagnosis, training
from data.data_processor import DataProcessor
from knowledge_graph.kg_builder import KnowledgeGraph, KnowledgePoint
from utils import upload_drafts
from utils.auth import issue_token
from utils.diagnosis_state import publish_bundle

SECRET = 'synthetic-roster-secret'

USERS = {
    "users": {
        "teacher-a": {"role": "teacher", "password_hash": ""},
        "teacher-b": {"role": "teacher", "password_hash": ""},
        "stu-3": {"role": "student", "student_id": "3", "class_id": "class_a",
                  "teacher_id": "teacher-a", "approval_status": "approved"},
        "stu-4": {"role": "student", "student_id": "4", "class_id": "class_a",
                  "teacher_id": "teacher-a", "approval_status": "pending"},
    },
    "classes": {"class_a": {"id": "class_a", "name": "数科251",
                            "teacher_id": "teacher-a", "invite_code": "CODE"}},
}


class _FakeModel:
    """publish_bundle 只会读取维度配置并保存权重。"""

    num_questions = 3
    embed_dim = 8
    dropout = SimpleNamespace(p=0.1)
    question_aggregation = 'mean'
    use_knowledge_attention = True

    def state_dict(self):
        return {}

    def get_student_mastery(self, student_id, kp_ids, device):
        return np.full(len(kp_ids), .5)


def _graph():
    graph = KnowledgeGraph()
    for kp in range(1, 4):
        graph.add_node(KnowledgePoint(kp, 'Synthetic KP', 'Synthetic chapter', .3, []))
    graph._build_adjacency_matrix()
    return graph


def _processor(students=('1', '2', '3', '4', '5')):
    proc = DataProcessor(3)
    for sid in students:
        for qid in ('Q1', 'Q2', 'Q3'):
            proc.add_record(sid, qid, [1], 1)
    return proc


def headers(user, role):
    return {'Authorization': 'Bearer ' + issue_token(user, role, SECRET)}


@pytest.fixture
def users_path(tmp_path, monkeypatch):
    path = tmp_path / 'users.json'
    path.write_text(json.dumps(USERS, ensure_ascii=False), encoding='utf-8')
    monkeypatch.setattr(auth, 'PATH', str(path))
    return path


@pytest.fixture
def app(tmp_path, users_path, monkeypatch):
    monkeypatch.setenv('AUTH_TOKEN_SECRET', SECRET)
    application = FastAPI()
    state = application.state
    state.kg = _graph()
    state.data_processor = _processor()
    state.model = _FakeModel()
    state.model_ready, state.device = True, 'cpu'
    # 版本归属：数据集由 teacher-a 导入并发布。
    state.model_metadata = {'version': 'synthetic-current', 'record_count': 15,
                            'teacher_id': 'teacher-a', 'class_id': 'class_a'}
    state.diagnosis_data_dir = str(tmp_path)
    state._train_lock = threading.RLock()
    state._training_jobs, state._current_job_id = {}, None
    state._data_mutation_revision = 0
    application.include_router(diagnosis.router)
    application.include_router(training.router)
    return application


def test_publish_bundle_records_dataset_owner(tmp_path):
    data_dir = tmp_path / 'data'
    data_dir.mkdir()
    metadata = publish_bundle(str(data_dir), 'v-owner', _processor(('1',)), _graph(), _FakeModel(),
                              {'ok': True}, version_meta={'teacher_id': 'teacher-a',
                                                          'class_id': 'class_a',
                                                          'draft_id': 'abcdef123456'})
    assert metadata['teacher_id'] == 'teacher-a' and metadata['class_id'] == 'class_a'
    active = json.loads((data_dir / 'diagnosis_active.json').read_text(encoding='utf-8'))
    assert active['teacher_id'] == 'teacher-a' and active['draft_id'] == 'abcdef123456'
    assert active['version'] == 'v-owner' and active['record_count'] == 3


def test_owner_teacher_sees_whole_roster_with_registration_flags(app):
    client = TestClient(app)
    body = client.get('/api/students', headers=headers('teacher-a', 'teacher')).json()
    assert body['total'] == 5
    rows = {row['student_name']: row for row in body['students']}
    assert rows['1']['registered'] is False and rows['1']['approval_status'] is None
    assert rows['3']['registered'] is True and rows['3']['approval_status'] == 'approved'
    assert rows['3']['class_name'] == '数科251'
    assert rows['4']['approval_status'] == 'pending'
    # 名单人数与账号注册无关，未注册学生同样有成绩与掌握度。
    mastery = client.get('/api/mastery/1', headers=headers('teacher-a', 'teacher'))
    assert mastery.status_code == 200
    assert mastery.json()['student_id'] == 1


def test_other_teacher_is_still_limited_to_own_class(app):
    client = TestClient(app)
    body = client.get('/api/students', headers=headers('teacher-b', 'teacher')).json()
    assert body['total'] == 0
    assert client.get('/api/mastery/1',
                      headers=headers('teacher-b', 'teacher')).status_code == 403


def test_admin_sees_roster_without_dataset_ownership(app):
    client = TestClient(app)
    body = client.get('/api/students', headers=headers('admin-1', 'admin')).json()
    assert body['total'] == 5


def test_class_stats_counts_roster_registration(app):
    client = TestClient(app)
    body = client.get('/api/class-stats', headers=headers('teacher-a', 'teacher')).json()
    assert body['total_students'] == 5
    assert body['registered_count'] == 2
    assert body['pending_count'] == 1
    # 待重训名单与「待审核」不是同一含义，二者不能混用。
    assert body['pending_student_ids'] == []


def test_draft_version_meta_carries_importer_and_class(app, users_path):
    draft = upload_drafts.create_draft(app.state.diagnosis_data_dir, _processor(),
                                       filename='synthetic.csv', owner='teacher-a')
    request = SimpleNamespace(app=SimpleNamespace(state=app.state))
    meta = training._draft_version_meta(request, draft['draft_id'])
    assert meta == {'draft_id': draft['draft_id'], 'teacher_id': 'teacher-a', 'class_id': 'class_a'}


def test_rebuild_inherits_dataset_owner(app):
    request = SimpleNamespace(app=SimpleNamespace(state=app.state))
    assert training._inherited_version_meta(request) == {'teacher_id': 'teacher-a',
                                                         'class_id': 'class_a'}
    app.state.model_metadata = {'version': 'legacy-unversioned'}
    assert training._inherited_version_meta(request) == {}


def test_batch_csv_duplicate_hints_at_grade_import():
    from api.routers.grading import _parse_batch_csv
    with pytest.raises(HTTPException) as error:
        _parse_batch_csv('学号,1,2\nS001,1,0\n001,0,1\n')
    assert error.value.status_code == 400
    assert '成绩明细' in error.value.detail
