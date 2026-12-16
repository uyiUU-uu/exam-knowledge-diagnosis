"""成绩导入两步流程：教师落草稿只校验，管理员审核发布才训练并切换诊断版本。"""
import threading
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.routers import training
from data.data_processor import DataProcessor
from knowledge_graph.kg_builder import KnowledgeGraph, KnowledgePoint
from utils import upload_drafts
from utils.auth import issue_token

SECRET = 'synthetic-upload-secret'
CSV = 'student_id,question_id,kp_ids,correct\nS007,Q1,1,1\nS007,Q2,1,0\nS007,Q3,1,1\n'


class _NoThread:
    """导入草稿阶段不允许出现任何后台训练线程。"""

    def __init__(self, *args, **kwargs):
        raise AssertionError('导入草稿阶段不得启动后台训练线程')


class _InlineThread:
    """审核发布时立即执行目标函数，便于同步断言草稿状态。"""

    def __init__(self, target, args=(), kwargs=None, **thread_options):
        self.target, self.args, self.kwargs = target, args, kwargs or {}

    def start(self):
        self.target(*self.args, **self.kwargs)


def _graph():
    graph = KnowledgeGraph()
    for kp in range(1, 4):
        graph.add_node(KnowledgePoint(kp, 'Synthetic KP', 'Synthetic chapter', .3, []))
    graph._build_adjacency_matrix()
    return graph


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv('AUTH_TOKEN_SECRET', SECRET)
    application = FastAPI()
    state = application.state
    state.kg = _graph()
    proc = DataProcessor(3)
    for qid in ('Q1', 'Q2', 'Q3'):
        proc.add_record('S007', qid, [1], 1)
    state.data_processor = proc
    state.model = SimpleNamespace(get_student_mastery=lambda sid, kps, device: np.full(len(kps), .8))
    state.model_ready, state.device = True, 'cpu'
    state.model_metadata = {'version': 'synthetic-current', 'record_count': 3}
    state.diagnosis_data_dir = str(tmp_path)
    state._train_lock = threading.RLock()
    state._training_jobs, state._current_job_id = {}, None
    state._data_mutation_revision = 0
    application.include_router(training.router)
    return application


def headers(user, role):
    return {'Authorization': 'Bearer ' + issue_token(user, role, SECRET)}


def upload(client, user='teacher-1', role='teacher', csv=CSV):
    return client.post('/api/upload', files={'file': ('synthetic.csv', csv.encode(), 'text/csv')},
                       headers=headers(user, role))


def test_teacher_import_only_creates_a_draft(app, monkeypatch):
    monkeypatch.setattr(training, 'threading', SimpleNamespace(Thread=_NoThread))
    client = TestClient(app)
    response = upload(client)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['status'] == upload_drafts.STATUS_DRAFT and body['total_records'] == 3
    assert app.state._training_jobs == {} and app.state._current_job_id is None
    assert app.state.model_metadata['version'] == 'synthetic-current'
    meta = upload_drafts.read_draft(app.state.diagnosis_data_dir, body['draft_id'])
    assert meta['owner'] == 'teacher-1' and meta['status'] == upload_drafts.STATUS_DRAFT
    assert meta['source_type'] == 'uploaded_unverified'


def test_teacher_sees_only_own_draft_and_cannot_publish(app, monkeypatch):
    monkeypatch.setattr(training, 'threading', SimpleNamespace(Thread=_NoThread))
    client = TestClient(app)
    draft_id = upload(client).json()['draft_id']
    own = client.get('/api/uploads', headers=headers('teacher-1', 'teacher')).json()
    assert own['can_publish'] is False
    assert [row['draft_id'] for row in own['uploads']] == [draft_id]
    other = client.get('/api/uploads', headers=headers('teacher-2', 'teacher')).json()
    assert other['uploads'] == []
    assert client.get(f'/api/uploads/{draft_id}', headers=headers('teacher-2', 'teacher')).status_code == 403
    assert client.post(f'/api/uploads/{draft_id}/publish',
                       headers=headers('teacher-1', 'teacher')).status_code == 403


def test_admin_publish_starts_training_only_once(app, monkeypatch):
    monkeypatch.setattr(training, 'threading', SimpleNamespace(Thread=_NoThread))
    client = TestClient(app)
    draft_id = upload(client).json()['draft_id']
    captured = []

    class Worker:
        def __init__(self, target, args=(), kwargs=None, **thread_options):
            captured.append((target, args))

        def start(self):
            pass

    monkeypatch.setattr(training, 'threading', SimpleNamespace(Thread=Worker))
    admin = client.get('/api/uploads', headers=headers('admin-1', 'admin')).json()
    assert admin['can_publish'] is True and admin['uploads'][0]['draft_id'] == draft_id
    response = client.post(f'/api/uploads/{draft_id}/publish', headers=headers('admin-1', 'admin'))
    assert response.status_code == 200, response.text
    job_id = response.json()['job_id']
    assert app.state._current_job_id == job_id
    assert captured and captured[0][0] is training._train_draft_and_record
    assert upload_drafts.read_draft(app.state.diagnosis_data_dir, draft_id)['status'] == upload_drafts.STATUS_PUBLISHING
    again = client.post(f'/api/uploads/{draft_id}/publish', headers=headers('admin-1', 'admin'))
    assert again.status_code == 409
    assert client.get(f'/api/training-status/{job_id}',
                      headers=headers('teacher-1', 'teacher')).status_code == 200


def test_failed_publish_is_recorded_on_the_draft(app, monkeypatch):
    monkeypatch.setattr(training, 'threading', SimpleNamespace(Thread=_NoThread))
    client = TestClient(app)
    draft_id = upload(client).json()['draft_id']

    def fail_training(request, job_id, proc, kg_override=None, version_meta=None):
        training.get_training_jobs(request)[job_id].update(
            status='failed', finished=True, error='synthetic training failure')

    monkeypatch.setattr(training, '_train_model_and_swap', fail_training)
    monkeypatch.setattr(training, 'threading', SimpleNamespace(Thread=_InlineThread))
    response = client.post(f'/api/uploads/{draft_id}/publish', headers=headers('admin-1', 'admin'))
    assert response.status_code == 200, response.text
    meta = upload_drafts.read_draft(app.state.diagnosis_data_dir, draft_id)
    assert meta['status'] == upload_drafts.STATUS_FAILED
    assert meta['error'] == 'synthetic training failure'
    assert app.state.model_metadata['version'] == 'synthetic-current'


def test_publish_rejects_draft_referencing_removed_knowledge_point(app, monkeypatch):
    monkeypatch.setattr(training, 'threading', SimpleNamespace(Thread=_NoThread))
    client = TestClient(app)
    csv = 'student_id,question_id,kp_ids,correct\nS007,Q1,1,1\nS007,Q2,3,0\nS007,Q3,1,1\n'
    draft_id = upload(client, csv=csv).json()['draft_id']
    del app.state.kg.nodes[3]
    response = client.post(f'/api/uploads/{draft_id}/publish', headers=headers('admin-1', 'admin'))
    assert response.status_code == 400
    assert '知识点已不在当前图谱中' in response.json()['detail']
    assert app.state._training_jobs == {}
