"""Synthetic regressions for import, grade aliases, graph edits and practice history."""
import copy
import json
import threading
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from api.routers import diagnosis, kg as kg_router, training
from data.data_processor import DataProcessor
from knowledge_graph.kg_builder import KnowledgeGraph, KnowledgePoint
from utils.grade_store import GradeStore
from utils.progress_tracker import ProgressTracker
from utils.remediation_tasks import RemediationTasks
from utils import recommender, upload_drafts


@pytest.fixture
def isolated_app(tmp_path):
    app = FastAPI()
    graph = KnowledgeGraph()
    for kp in range(1, 4):
        graph.add_node(KnowledgePoint(kp, 'Synthetic KP', 'Synthetic chapter', .3, []))
    graph._build_adjacency_matrix()
    proc = DataProcessor(3)
    for qid in ('Q1', 'Q2', 'Q3'):
        proc.add_record('S007', qid, [1], 1)
    state = app.state
    state.kg, state.data_processor = graph, proc
    state.model = SimpleNamespace(get_student_mastery=lambda sid, kps, device: np.full(len(kps), .8))
    state.model_ready, state.device = True, 'cpu'
    state.model_metadata = {'version': 'synthetic-original', 'record_count': 3}
    state.grade_store = GradeStore(str(tmp_path))
    state.tracker = ProgressTracker(str(tmp_path))
    state.diagnosis_data_dir = str(tmp_path)
    state._train_lock = threading.RLock()
    state._training_jobs, state._current_job_id = {}, None
    state._data_mutation_revision = 0
    app.include_router(training.router)
    app.include_router(kg_router.router)
    app.include_router(diagnosis.router)
    return app


@pytest.mark.parametrize('csv,reason', [
    ('student_id,kp_ids,correct\nS007,1,1\nS007,1,0\nS007,1,1\n', '缺少题号'),
    ('student_id,question_id,kp_ids,correct\nS007,,1,1\n', '题号列存在空值'),
    ('student_id,question_id,kp_ids,correct\nS007,   ,1,1\n', '题号列存在空值'),
    ('student_id,question_id,kp_ids,correct\nS007,Q1,1,1\nS007,Q1,1,0\nS007,Q1,1,1\n', '独立训练评估'),
    ('student_id,question_id,kp_ids,correct\nS007,Q1,1,1\nS008,Q2,1,0\nS009,Q3,1,1\n', '独立训练评估'),
])
def test_invalid_import_rejected_before_job_reservation(isolated_app, monkeypatch, csv, reason):
    app = isolated_app
    def unexpected_thread(*args, **kwargs):
        pytest.fail('Invalid data must not start a worker')
    monkeypatch.setattr(training, 'threading', SimpleNamespace(Thread=unexpected_thread))
    old_proc = app.state.data_processor
    response = TestClient(app).post('/api/upload', files={'file': ('synthetic.csv', csv.encode(), 'text/csv')})
    assert response.status_code == 400, response.text
    assert reason in response.json()['detail']
    assert app.state._training_jobs == {} and app.state._current_job_id is None
    assert app.state.data_processor is old_proc
    assert app.state.model_metadata['version'] == 'synthetic-original'


def test_valid_import_only_saves_a_draft_and_reserves_independent_groups(isolated_app, monkeypatch):
    def unexpected_thread(*args, **kwargs):
        pytest.fail('教师导入成绩只应生成草稿，不得启动训练线程')
    monkeypatch.setattr(training, 'threading', SimpleNamespace(Thread=unexpected_thread))
    csv = 'student_id,question_id,kp_ids,correct\nS007,Q1,1,1\nS007,Q1,1,0\nS007,Q2,1,0\nS007,Q3,1,1\n'
    response = TestClient(isolated_app).post('/api/upload', files={'file': ('synthetic.csv', csv.encode(), 'text/csv')})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload['status'] == upload_drafts.STATUS_DRAFT
    assert isolated_app.state._training_jobs == {} and isolated_app.state._current_job_id is None
    assert isolated_app.state.model_metadata['version'] == 'synthetic-original'
    proc = upload_drafts.load_draft_processor(isolated_app.state.diagnosis_data_dir, payload['draft_id'])
    groups = [{(int(s), int(q)) for s, q in zip(part[0], part[4])}
              for part in proc.train_val_test_split()[:3]]
    assert all(groups) and all(not groups[i] & groups[j] for i in range(3) for j in range(i))


def save_evidence(store, sid, failure, timestamp, session=None):
    raw = {'programming': [{'sandbox': {'failure_types': [failure] if failure else []}}]}
    entry = store.save_exam(sid, raw, session_id=session)
    entry['timestamp'] = timestamp
    return entry


@pytest.mark.parametrize('path_sid', ['7', 'S007'])
def test_prefixed_latest_grade_unlocks_prescription_and_training(isolated_app, tmp_path, monkeypatch, path_sid):
    store = isolated_app.state.grade_store
    save_evidence(store, '7', 'runtime_error', '2026-01-01T10:00:00', 'older')
    save_evidence(store, 'S007', 'timeout', '2026-01-02T10:00:00')
    save_evidence(store, 'S008', 'wrong_answer', '2026-01-03T10:00:00', 'other-student')
    monkeypatch.setattr(diagnosis, 'tasks', RemediationTasks(str(tmp_path / 'synthetic_tasks.json')))
    client = TestClient(isolated_app)
    response = client.get('/api/prescription/' + path_sid)
    assert response.status_code == 200, response.text
    assert [row['type'] for row in response.json()['code_advice']] == ['timeout']
    task = client.post('/api/code-remediation/' + path_sid + '/start')
    assert task.status_code == 200, task.text
    assert task.json()['student_id'] == '7'
    assert task.json()['plan']['failure_types'] == ['timeout']


def test_latest_clean_alias_does_not_reuse_older_failure(isolated_app):
    store = isolated_app.state.grade_store
    save_evidence(store, 'S007', 'timeout', '2026-01-01T10:00:00', 'older')
    save_evidence(store, 'stu-007', None, '2026-01-02T10:00:00', 'newer')
    response = TestClient(isolated_app).get('/api/prescription/7')
    assert response.status_code == 200, response.text
    assert response.json()['code_advice'] == []


def test_latest_saved_grade_wins_when_timestamps_tie(isolated_app):
    store = isolated_app.state.grade_store
    save_evidence(store, 'S007', 'timeout', '2026-01-01T10:00:00', 'older')
    save_evidence(store, 'S007', None, '2026-01-01T10:00:00', 'newer')
    response = TestClient(isolated_app).get('/api/prescription/7')
    assert response.status_code == 200, response.text
    assert response.json()['code_advice'] == []


def test_wrong_owner_inside_matching_grade_key_is_ignored(isolated_app):
    store = isolated_app.state.grade_store
    entry = save_evidence(store, 'S007', 'timeout', '2026-01-01T10:00:00')
    entry['student_id'] = 'S008'
    response = TestClient(isolated_app).get('/api/prescription/7')
    assert response.status_code == 200, response.text
    assert response.json()['code_advice'] == []


def test_prescription_alias_resolution_keeps_student_authorization(isolated_app, monkeypatch):
    from api import security
    monkeypatch.setattr(security, 'require_authenticated', lambda request: {'role': 'student', 'sub': 'S007'})
    save_evidence(isolated_app.state.grade_store, 'S007', 'timeout', '2026-01-01T10:00:00')
    client = TestClient(isolated_app)
    assert client.get('/api/prescription/S008').status_code == 403
    assert client.get('/api/prescription/7').status_code == 200


def test_duplicate_prerequisites_are_one_restorable_dependency(isolated_app, tmp_path, monkeypatch):
    candidates = []
    def capture(request, reason, candidate, base_kg=None):
        training._validate_training_graph(candidate)
        candidates.append(candidate)
        return 'synthetic-job'
    monkeypatch.setattr(kg_router, '_start_rebuild_job', capture)
    original = isolated_app.state.kg
    response = TestClient(isolated_app).post('/api/kg/nodes', json={
        'name': 'Synthetic new KP', 'prerequisites': [1, 1, 2, 1, 2]})
    assert response.status_code == 200, response.text
    candidate = candidates[0]
    assert candidate.nodes[4].prerequisites == [1, 2]
    assert original is isolated_app.state.kg and 4 not in original.nodes
    path = tmp_path / 'synthetic_graph.json'
    candidate.save_to_file(str(path))
    restored = KnowledgeGraph()
    assert restored.load_from_file(str(path))
    assert restored.to_dict() == candidate.to_dict()


@pytest.mark.parametrize('problem', ['duplicate', 'cycle', 'unknown', 'self', 'empty'])
def test_nonrestorable_graph_never_starts_rebuild(isolated_app, monkeypatch, problem):
    graph = copy.deepcopy(isolated_app.state.kg)
    if problem == 'duplicate': graph.nodes[2].prerequisites = [1, 1]
    elif problem == 'cycle':
        graph.nodes[1].prerequisites = [2]
        graph.nodes[2].prerequisites = [1]
    elif problem == 'unknown': graph.nodes[2].prerequisites = [99]
    elif problem == 'self': graph.nodes[2].prerequisites = [2]
    else: graph.nodes.clear()
    def unexpected_thread(*args, **kwargs): pytest.fail('Invalid graph must not start a worker')
    monkeypatch.setattr(training, 'threading', SimpleNamespace(Thread=unexpected_thread))
    request = Request({'type': 'http', 'app': isolated_app, 'headers': []})
    with pytest.raises(HTTPException) as error:
        training._start_rebuild_job(request, 'Synthetic graph validation', graph)
    assert error.value.status_code == 400
    assert isolated_app.state._training_jobs == {} and isolated_app.state._current_job_id is None


def test_invalid_graph_worker_cannot_publish_bundle(isolated_app, tmp_path):
    graph = copy.deepcopy(isolated_app.state.kg)
    graph.nodes[2].prerequisites = [1, 1]
    request = Request({'type': 'http', 'app': isolated_app, 'headers': []})
    job = training._start_job(request, 'Synthetic invalid publication')
    training._train_model_and_swap(request, job, isolated_app.state.data_processor, graph)
    assert isolated_app.state._training_jobs[job]['status'] == 'failed'
    assert isolated_app.state.model_metadata['version'] == 'synthetic-original'
    assert not (tmp_path / 'diagnosis_active.json').exists()


@pytest.mark.parametrize('correct_levels,expected', [
    (set(), '入门'), ({'入门'}, '进阶'), ({'进阶'}, '挑战'), ({'挑战'}, '挑战'),
    ({'入门', '挑战'}, '挑战'), ({'进阶', '挑战'}, '挑战'), ({'unknown'}, '入门'),
])
def test_ladder_advances_from_highest_reached_level(correct_levels, expected):
    profile = {'kp_progress': {1: {'correct_levels': correct_levels}}}
    assert recommender.ladder_start_level(1, profile)['start'] == expected


def test_injected_profile_is_alias_scoped_namespace_safe_and_ordered(monkeypatch):
    from utils import exposure_log, question_bank
    monkeypatch.setattr(question_bank, 'get_question_by_id', lambda qid:
                        {'id': qid, 'kp_id': 1, 'difficulty': '进阶'} if qid == 'QTEST' else None)
    def unexpected_global_read(*args, **kwargs): pytest.fail('Injected history must not read global data')
    monkeypatch.setattr(recommender, '_practice_records', unexpected_global_read)
    monkeypatch.setattr(exposure_log, 'exposure_counts', unexpected_global_read)
    rows = [
        {'student_id': '7', 'question_id': 'practice:QTEST', 'correct': False, 'timestamp': '2026-01-02'},
        {'student_id': 'S007', 'question_id': 'QTEST', 'correct': True, 'timestamp': '2026-01-01'},
        {'student_id': 'S008', 'question_id': 'QTEST', 'correct': True, 'timestamp': '2026-01-03'},
        {'student_id': '7', 'question_id': 'exambank:QTEST', 'correct': True, 'timestamp': '2026-01-04'},
        {'student_id': '7', 'question_id': 'unknown:QTEST', 'correct': True, 'timestamp': '2026-01-05'},
    ]
    profile = recommender.student_profile('S007', records=rows, exposed_keys={'practice:QOTHER'})
    slot = profile['per_item']['practice:QTEST']
    assert slot['n'] == 2 and slot['correct'] == 1 and slot['last_correct'] is False
    assert profile['wrong_keys'] == {'practice:QTEST'}
    assert profile['exposed_keys'] == {'practice:QOTHER'}
    assert recommender.ladder_start_level(1, profile)['start'] == '挑战'


def test_legacy_profile_reads_alias_history_and_exposure(tmp_path, monkeypatch):
    from utils import exposure_log, question_bank
    monkeypatch.setattr(recommender, '_DATA_DIR', str(tmp_path))
    monkeypatch.setattr(question_bank, 'get_question_by_id', lambda qid:
                        {'id': qid, 'kp_id': 1, 'difficulty': '入门'} if qid == 'QTEST' else None)
    rows = [
        {'student_id': 'S007', 'question_id': 'practice:QTEST', 'correct': True},
        {'student_id': 'S008', 'question_id': 'QTEST', 'correct': False},
    ]
    (tmp_path / 'progress_data.json').write_text(json.dumps({'records': rows}), encoding='utf-8')
    queried = []
    def counts(sid):
        queried.append(sid)
        return {'practice:QOTHER': 2}
    monkeypatch.setattr(exposure_log, 'exposure_counts', counts)
    profile = recommender.student_profile('7')
    assert profile['per_item']['practice:QTEST']['n'] == 1
    assert profile['wrong_keys'] == set() and profile['exposed_keys'] == {'practice:QOTHER'}
    assert queried == ['7']


def prerequisite_graph():
    graph = KnowledgeGraph()
    graph.add_node(KnowledgePoint(1, 'Known prerequisite', 'Synthetic chapter', .3, []))
    graph.add_node(KnowledgePoint(2, 'Unobserved prerequisite', 'Synthetic chapter', .3, []))
    graph.add_node(KnowledgePoint(3, 'Current topic', 'Synthetic chapter', .3, [1, 2]))
    graph._build_adjacency_matrix()
    return graph


@pytest.mark.parametrize('mastery,expected', [
    ({}, .5), ({1: .9}, .7), ({1: .9, 2: .3}, .6), ({1: None, 2: .3}, .4),
])
def test_unknown_prerequisite_has_neutral_readiness(mastery, expected):
    graph = prerequisite_graph()
    assert recommender.readiness_of(graph, 3, mastery) == expected
    assert recommender.readiness_of(graph, 1, mastery) == 1.0


def test_unobserved_prerequisite_not_recalled_as_weak():
    pool, reasons = recommender.candidate_kps(prerequisite_graph(), {1: .9, 3: .2})
    assert pool == [3] and reasons == {3: 'weak'}


@pytest.mark.parametrize('known_score', [.9, .2])
def test_session_recommendation_names_missing_evidence_without_ready_claim(monkeypatch, known_score):
    graph = prerequisite_graph()
    question = {'id': 'QSYNTHETIC', 'kp_id': 3, 'difficulty': '入门',
                'stem': 'Synthetic practice', 'options': {'A': 'Synthetic option'}}
    monkeypatch.setattr(recommender, 'QUESTIONS', [question])
    monkeypatch.setattr(recommender, 'policy_config', lambda: {'policies': {
        'weighted_v1': {'label': 'Synthetic policy', 'weights': recommender.DEFAULT_WEIGHTS}}})
    monkeypatch.setattr(recommender.item_stats, 'estimate_p_correct', lambda *args: {'p': .5, 'source': 'synthetic'})
    monkeypatch.setattr(recommender.item_stats, 'access_fit', lambda *args: .5)
    profile = recommender.student_profile('7', records=[], exposed_keys=[])
    result = recommender.recommend('7', {1: known_score, 3: .2}, graph, policy='weighted_v1', profile=profile)
    item = result['items'][0]
    assert item['score_detail']['ready'] == round((known_score + .5) / 2, 4)
    text = '\n'.join(item['reasons'])
    assert 'Unobserved prerequisite' in text and '暂无本次考试或个体诊断证据' in text
    assert '已就绪' not in text
    if known_score < recommender.PREREQ_THRESHOLD:
        failed_rule = next(reason for reason in item['reasons'] if '尚未达标' in reason)
        assert 'Known prerequisite' in failed_rule and 'Unobserved prerequisite' not in failed_rule
    assert 2 not in result['ladder_start']
