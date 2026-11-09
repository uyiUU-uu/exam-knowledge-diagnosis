"""Model lifecycle and evidence regression; all files use isolated temporary directories."""
import copy
import json
import threading
from types import SimpleNamespace

import numpy as np
import pytest
import torch
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from api.routers import diagnosis, grading, kg as kg_router, training
from data.data_processor import DataProcessor
from knowledge_graph.kg_builder import KnowledgeGraph, KnowledgePoint
from model.diagnosis_model import CognitiveDiagnosisModel, KnowledgeAwareAttention
from utils.diagnosis_state import active_bundle, publish_bundle
from utils.grade_store import GradeStore
from utils.progress_tracker import ProgressTracker


def small_graph():
    graph = KnowledgeGraph()
    for k in range(1, 4):
        graph.add_node(KnowledgePoint(k, 'KP' + str(k), 'chapter', .3, [k - 1] if k > 1 else []))
    graph._build_adjacency_matrix()
    return graph


def processor():
    proc = DataProcessor(3)
    for sid in ('S001', '20260002'):
        for q in range(8):
            proc.add_record(sid, f'Q{q}', [1, 2], q % 2, kp_scores={1:.2, 2:.8})
    return proc


def application(tmp_path):
    app = FastAPI()
    state = app.state
    state.kg = small_graph()
    state.data_processor = processor()
    state.device = 'cpu'
    state.model = CognitiveDiagnosisModel(2, 3, adjacency_matrix=state.kg.adjacency_matrix, num_questions=8)
    state.model_ready = True
    state.model_metadata = {'version':'old', 'record_count':16, 'stale':False}
    state.diagnosis_data_dir = str(tmp_path)
    state._train_lock = threading.RLock()
    state._training_jobs = {}
    state._current_job_id = None
    state._data_mutation_revision = 0
    state.grade_store = GradeStore(str(tmp_path))
    state.tracker = ProgressTracker(str(tmp_path))
    return app, Request({'type':'http', 'app':app, 'headers':[]})


def test_grouped_split_no_leakage_and_retains_dimension_evidence():
    proc = processor()
    proc.add_record('S001', 'Q0', [1, 2], 1, kp_scores={1:.1, 2:.9})
    splits = proc.train_val_test_split()[:3]
    groups = [{(int(s), int(q)) for s, q in zip(part[0], part[4])} for part in splits]
    assert all(not groups[a] & groups[b] for a, b in ((0,1), (0,2), (1,2)))
    assert set(splits[0][0]) == {1,2}
    assert sum(len(part[0]) for part in splits) == 17
    assert all(part[6].sum() == 2 * len(part[0]) for part in splits)
    assert any(np.any(part[5][:,0] != part[5][:,1]) for part in splits)


def test_question_difficulty_produces_distinct_predictions_and_gradients():
    model = CognitiveDiagnosisModel(1, 3, num_questions=2, use_knowledge_attention=False, dropout=0)
    with torch.no_grad(): model.question_difficulty.weight[2] = 1.5
    student = torch.tensor([1,1]); kps = torch.tensor([[1,2],[1,2]]); masks = torch.ones(2,2)
    probabilities = model.predict_question(student,kps,masks,torch.tensor([1,2]))
    assert probabilities[0] > probabilities[1]
    torch.nn.functional.binary_cross_entropy(probabilities,torch.tensor([1.,0.])).backward()
    assert model.question_difficulty.weight.grad[1:].abs().sum() > 0


def test_isolated_attention_has_no_unrelated_concept_influence():
    layer = KnowledgeAwareAttention(4, 3, np.eye(4,dtype=np.float32))
    ids = torch.tensor([[1]])
    before = layer(ids).detach().clone()
    with torch.no_grad(): layer.kp_embedding.weight[2:] += 100
    torch.testing.assert_close(before, layer(ids).detach())


@pytest.mark.parametrize('middle', [.95, None])
def test_mastered_or_unobserved_intermediate_blocks_candidate_chain(middle):
    graph = small_graph()
    mastery = {1:.2,3:.2}
    if middle is not None: mastery[2] = middle
    result = graph.analyze_weak_roots(mastery,[1,3])
    assert {r['kp_id'] for r in result['roots']} == {1,3}
    assert all(r['impact'] == 0 for r in result['roots'])
    assert result['causal_claim'] is False


def test_invalid_graph_file_never_mutates_existing_graph(tmp_path):
    graph = small_graph(); before = copy.deepcopy(graph.to_dict())
    cyclic = copy.deepcopy(before); cyclic['nodes'][0]['prerequisites'] = [3]
    path = tmp_path / 'bad.json'; path.write_text(json.dumps(cyclic),encoding='utf-8')
    assert graph.load_from_file(str(path)) is False
    assert graph.to_dict() == before


def test_failed_bundle_publication_preserves_active_version(tmp_path, monkeypatch):
    graph, proc = small_graph(), processor()
    model = CognitiveDiagnosisModel(2,3,adjacency_matrix=graph.adjacency_matrix,num_questions=8)
    publish_bundle(tmp_path,'first',proc,graph,model,{})
    monkeypatch.setattr(torch,'save',lambda *args,**kwargs: (_ for _ in ()).throw(OSError('disk unavailable')))
    with pytest.raises(OSError): publish_bundle(tmp_path,'failed',proc,graph,model,{})
    assert active_bundle(tmp_path)[1]['version'] == 'first'


def test_checkpoint_rejects_same_size_different_identity_map(tmp_path):
    from api.server import load_state_dict_compat
    model = CognitiveDiagnosisModel(2,3,use_knowledge_attention=False)
    path = tmp_path / 'model.pth'
    torch.save({'state_dict':model.state_dict(),'student_map':{'A':1,'B':2}},path)
    assert not load_state_dict_compat(model,str(path),2,'cpu',{'B':1,'A':2},{})


def test_raw_student_identifier_resolves_embedding_index(tmp_path):
    app, request = application(tmp_path)
    app.state.model.get_student_mastery = lambda sid,kps,device: np.full(len(kps),sid / 10)
    result = diagnosis.get_mastery(request,20260002)
    assert result['average_mastery'] == .2
    assert result['student_id'] == 20260002


def test_complete_prescription_is_returned(tmp_path):
    app, request = application(tmp_path)
    app.state.model.get_student_mastery = lambda sid,kps,device: np.full(len(kps),.25)
    result = diagnosis.get_prescription(request,1)
    assert result['summary']['total_weak'] == 3
    assert result['stages'] and result['code_remediation'] is not None


def test_real_small_training_activates_one_consistent_bundle(tmp_path, monkeypatch):
    app, request = application(tmp_path)
    old_threads = torch.get_num_threads(); torch.set_num_threads(1)
    monkeypatch.setenv('DIAGNOSIS_TRAIN_EPOCHS','2')
    job = training._start_job(request,'isolated test',16,2)
    try: training._train_model_and_swap(request,job,copy.deepcopy(app.state.data_processor))
    finally: torch.set_num_threads(old_threads)
    state = app.state._training_jobs[job]
    assert state['status'] == 'finished', state['error']
    directory, metadata = active_bundle(tmp_path)
    assert metadata['version'] == app.state.model_metadata['version'] == job
    report = json.loads((directory / 'training_report.json').read_text(encoding='utf-8'))
    assert report['independent_test'] is True
    assert report['real_classroom_validated'] is False
    assert report['evaluation_results']['diagnosis_evaluated'] is False
    assert report['answer_prediction_baseline']['train_samples'] == report['split_sizes']['train']


def test_concurrent_new_evidence_prevents_stale_training_activation(tmp_path,monkeypatch):
    app, request = application(tmp_path)
    proc = copy.deepcopy(app.state.data_processor)
    job = training._start_job(request,'isolated race')
    app.state._training_jobs[job]['source_revision'] = 0
    app.state._data_mutation_revision = 1
    monkeypatch.setenv('DIAGNOSIS_TRAIN_EPOCHS','1')
    threads = torch.get_num_threads(); torch.set_num_threads(1)
    try: training._train_model_and_swap(request,job,proc)
    finally: torch.set_num_threads(threads)
    assert app.state._training_jobs[job]['status'] == 'failed'
    assert app.state.model_metadata['version'] == 'old'
    assert not (tmp_path / 'diagnosis_active.json').exists()


def test_pending_cleanup_failure_does_not_undo_successful_activation(tmp_path, monkeypatch):
    from pathlib import Path
    app, request = application(tmp_path)
    pending = tmp_path / 'diagnosis_pending.json'
    pending.write_text(json.dumps(app.state.data_processor.to_dict()), encoding='utf-8')
    original_unlink = Path.unlink
    def fail_pending_cleanup(path, *args, **kwargs):
        if path == pending:
            raise PermissionError('file temporarily locked')
        return original_unlink(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'unlink', fail_pending_cleanup)
    monkeypatch.setenv('DIAGNOSIS_TRAIN_EPOCHS', '1')
    job = training._start_job(request, 'isolated cleanup test')
    threads = torch.get_num_threads(); torch.set_num_threads(1)
    try:
        training._train_model_and_swap(request, job, copy.deepcopy(app.state.data_processor))
    finally:
        torch.set_num_threads(threads)
    result = app.state._training_jobs[job]
    assert result['status'] == 'finished', result['error']
    assert result['cleanup_warning'] and pending.is_file()
    assert json.loads(pending.read_text(encoding='utf-8'))['_base_model_version'] == 'old'
    assert active_bundle(tmp_path)[1]['version'] == job == app.state.model_metadata['version']


def test_startup_ignores_pending_snapshot_from_previous_active_version(tmp_path, monkeypatch):
    from api import server
    from utils.diagnosis_state import pending_payload
    graph, previous = small_graph(), processor()
    previous_snapshot = pending_payload(previous, {'version': 'previous'})
    current = copy.deepcopy(previous)
    current.add_record('NEW-STUDENT', 'NEW-QUESTION', [1], 1)
    model = CognitiveDiagnosisModel(3, 3, adjacency_matrix=graph.adjacency_matrix, num_questions=9)
    publish_bundle(tmp_path, 'current', current, graph, model, {})
    (tmp_path / 'diagnosis_pending.json').write_text(json.dumps(previous_snapshot), encoding='utf-8')
    monkeypatch.setattr(server, 'DIAGNOSIS_DATA_DIR', str(tmp_path))
    monkeypatch.setattr(server, 'load_state_dict_compat', lambda *args, **kwargs: True)
    app = FastAPI(); server._init_app_state(app)
    assert app.state.model_metadata['version'] == 'current'
    assert app.state.data_processor.student_map == current.student_map
    assert app.state.model_update_pending is False
    assert app.state.model_metadata['stale'] is False


def test_valid_csv_upload_starts_isolated_worker(tmp_path,monkeypatch):
    app, request = application(tmp_path); app.include_router(training.router)
    captures = []
    class Thread:
        def __init__(self, target, args, **kwargs): captures.append((target,args))
        def start(self): pass
    monkeypatch.setattr(training,'threading',SimpleNamespace(Thread=Thread))
    response = TestClient(app).post('/api/upload',files={'file':('answer.CSV',b'student_id,question_id,kp_ids,correct\nS001,Q1,"[1,2]",1\nS001,Q2,"[1,2]",0\nS001,Q3,"[1,2]",1\n','text/csv')})
    assert response.status_code == 200,response.text
    assert captures[0][1][2].records[0].kp_ids == [1,2]
    assert app.state.model_metadata['version'] == 'old'


def test_practice_retry_updates_statistics_and_model_evidence_once(tmp_path,monkeypatch):
    app, _ = application(tmp_path); app.include_router(diagnosis.router)
    monkeypatch.setattr('utils.item_master.require_practice_key',lambda key: ('practice:QX',{'raw_id':'QX'}))
    monkeypatch.setattr('utils.question_bank.get_question_by_id',lambda qid: {'id':'QX','kp_id':1,'answer':'A','analysis':'why'})
    client = TestClient(app)
    body = {'student_id':'S001','question_id':'practice:QX','answer':'A','submission_id':'once','duration_sec':15}
    first, retry = client.post('/api/practice/submit',json=body), client.post('/api/practice/submit',json=body)
    assert first.status_code == retry.status_code == 200
    assert retry.json()['duplicate'] and retry.json()['correct_answer'] == 'A'
    assert len(app.state.tracker.data['records']) == 1
    assert len(app.state.data_processor.records) == 17
    assert retry.json()['model_metadata']['stale'] is True
    assert (tmp_path / 'diagnosis_pending.json').is_file()
    assert client.post('/api/practice/submit',json={**body,'answer':'B'}).status_code == 422


def test_tied_predictions_auc_is_half():
    from utils.metrics import compute_auc
    assert compute_auc([.5,.5,.5,.5],[0,1,0,1]) == .5


def test_restore_rejects_corrupt_identity_map():
    value = processor().to_dict(); value['student_map']['S001'] = 2
    with pytest.raises(ValueError): DataProcessor.from_dict(value)


def test_merge_rereads_processor_after_bundle_switch_under_lock(tmp_path):
    app, request = application(tmp_path)
    previous = app.state.data_processor
    current = copy.deepcopy(previous)
    class SwitchingLock:
        def __enter__(self): app.state.data_processor = current
        def __exit__(self,*args): pass
    app.state._train_lock = SwitchingLock()
    grading._merge_record(request,{'student_raw_id':'S001','question_raw_id':'Q0',
                                   'kp_ids':[1], 'correct':1, 'kp_scores':{1:.75}},'session')
    assert len(previous.records) == 16
    assert len(current.records) == 17
    restored = DataProcessor.from_dict(json.loads((tmp_path/'diagnosis_pending.json').read_text(encoding='utf-8')))
    assert restored.records[-1].kp_scores == {1:.75}


def test_startup_without_weights_registers_rebuild_with_request(tmp_path,monkeypatch):
    from api import server
    (tmp_path/'c_exam_data.csv').write_text('student_id,question_id,kp_ids,correct\n' +
        ''.join(f'{sid},Q{q},"[1]",{q%2}\n' for sid in (1,2) for q in range(3)),encoding='utf-8')
    monkeypatch.setattr(server,'DIAGNOSIS_DATA_DIR',str(tmp_path))
    monkeypatch.setattr(server,'load_state_dict_compat',lambda *args,**kwargs:False)
    captured=[]
    def rebuild(request,reason):
        captured.append((request,reason)); request.app.state._current_job_id='startup-job'; return 'startup-job'
    monkeypatch.setattr(training,'_start_rebuild_job',rebuild)
    app=FastAPI(); server._init_app_state(app)
    assert captured and captured[0][0].app is app
    assert app.state.model_ready is False
    assert app.state._current_job_id == 'startup-job'


def test_report_download_preserves_student_isolation_and_blocks_paths(tmp_path,monkeypatch):
    from api.routers import auth
    from api import server
    from utils.auth import issue_token
    from utils.report_access import register_report
    monkeypatch.setenv('AUTH_REQUIRED','true');monkeypatch.setenv('AUTH_TOKEN_SECRET','report-test-secret')
    monkeypatch.setattr(auth,'student_is_approved',lambda student:True)
    monkeypatch.setattr(server,'GRADE_REPORTS_DIR',str(tmp_path))
    app=FastAPI();app.include_router(grading.router)
    (tmp_path/'student.html').write_text('<h1>private report</h1>',encoding='utf-8')
    token=issue_token('S001','student','report-test-secret')
    request=Request({'type':'http','app':app,'headers':[(b'authorization',('Bearer '+token).encode())]})
    register_report(request,tmp_path,'student.html',['S001'],'session')
    client=TestClient(app)
    assert client.get('/api/grade/download?file=student.html').status_code == 401
    own={'Authorization':'Bearer '+token}
    assert client.get('/api/grade/download?file=student.html&session_id=session',headers=own).status_code == 200
    other={'Authorization':'Bearer '+issue_token('S002','student','report-test-secret')}
    assert client.get('/api/grade/download?file=student.html',headers=other).status_code == 404
    assert client.get('/api/grade/download?file=student.html&session_id=other',headers=own).status_code == 404
    assert client.get('/api/grade/download',params={'file':'../student.html'},headers=own).status_code == 400


def test_legacy_weights_without_maps_require_retraining(tmp_path):
    from api.server import load_state_dict_compat
    model=CognitiveDiagnosisModel(2,3,use_knowledge_attention=False)
    path=tmp_path/'old.pth';torch.save(model.state_dict(),path)
    assert not load_state_dict_compat(model,str(path),2,'cpu',{'A':1,'B':2},{'Q':1})
    assert load_state_dict_compat(model,str(path),2,'cpu')  # Only internal training checkpoints may omit maps.


def test_class_statistics_and_manual_diagnosis_mark_new_students_pending(tmp_path):
    app, request=application(tmp_path)
    app.state.data_processor.add_record('S003','Q0',[1],1)
    stats=diagnosis.get_class_stats(request)
    assert stats['total_students']==2 and stats['pending_student_ids']==['S003']
    result=training.run_diagnosis(request)
    assert result['total_students']==2 and result['pending_student_ids']==[3]
    with pytest.raises(HTTPException) as error:diagnosis.get_mastery(request,3)
    assert error.value.status_code==409


def test_html_report_uses_actual_details_and_can_be_downloaded(tmp_path,monkeypatch):
    from api import server
    app,_=application(tmp_path);app.include_router(grading.router)
    monkeypatch.setattr(server,'GRADE_REPORTS_DIR',str(tmp_path/'reports'))
    raw={'objective':{'results':[{'question_id':'Q0','correct':1,'score':2,'max_score':2}]},
         'programming':[{'question_id':'P1','max_score':10,'overall':None,'pending':True}],
         'short_answer':[], 'needs_review':[{'question_id':'P1'}], 'kp_mastery':{}}
    app.state.grade_store.save_exam('1',raw,'session')
    client=TestClient(app)
    generated=client.get('/api/grade/report/S001?fmt=html&session_id=session')
    assert generated.status_code==200,generated.text
    document=client.get(generated.json()['download_url'])
    assert document.status_code==200
    assert 'Q0' in document.text and 'P1' in document.text and '待人工复核' in document.text


def test_failed_pending_write_is_retried_without_duplicate_practice(tmp_path,monkeypatch):
    from utils import diagnosis_state
    app,_=application(tmp_path);app.include_router(diagnosis.router)
    monkeypatch.setattr('utils.item_master.require_practice_key',lambda key:('practice:QX',{'raw_id':'QX'}))
    monkeypatch.setattr('utils.question_bank.get_question_by_id',lambda key:{'id':'QX','kp_id':1,'answer':'A','analysis':'why'})
    original=diagnosis_state.atomic_json
    calls=[]
    def fail_once(*args):
        calls.append(args)
        if len(calls)==1:raise OSError('disk unavailable')
        return original(*args)
    monkeypatch.setattr(diagnosis_state,'atomic_json',fail_once)
    client=TestClient(app);body={'student_id':'S001','question_id':'practice:QX','answer':'A','submission_id':'retry-id'}
    assert client.post('/api/practice/submit',json=body).status_code==503
    assert app.state.pending_dirty
    assert client.post('/api/practice/submit',json=body).status_code==200
    assert not app.state.pending_dirty
    assert len(app.state.data_processor.records)==17 and len(app.state.tracker.data['records'])==1
    assert (tmp_path/'diagnosis_pending.json').is_file()


def test_rebuild_captures_graph_after_acquiring_version_lock(tmp_path,monkeypatch):
    app,request=application(tmp_path)
    newest=copy.deepcopy(app.state.kg)
    newest.add_node(KnowledgePoint(4,'new','chapter',.4,[3]));newest._build_adjacency_matrix()
    class SwitchingLock:
        def __enter__(self):app.state.kg=newest
        def __exit__(self,*args):pass
    captured=[]
    class Thread:
        def __init__(self,**kwargs):captured.append(kwargs['args'])
        def start(self):pass
    app.state._train_lock=SwitchingLock()
    monkeypatch.setattr(training,'threading',SimpleNamespace(Thread=Thread))
    training._start_rebuild_job(request,'snapshot')
    assert captured[0][3].max_id==4 and captured[0][2].num_kp==4


def test_remediation_advances_unanswered_questions_and_retry_retains_evidence(tmp_path,monkeypatch):
    from utils.remediation_tasks import RemediationTasks
    app,_=application(tmp_path);app.include_router(diagnosis.router)
    tasks=RemediationTasks(str(tmp_path/'tasks.json'));monkeypatch.setattr(diagnosis,'tasks',tasks)
    monkeypatch.setattr('utils.question_bank.get_question_by_id',lambda qid:{'id':qid,'kp_id':1,'answer':'A','stem':qid})
    task=tasks.start('1',{'baseline':['B1','B2'],'training':['T1'],'posttest':['P1']})
    client=TestClient(app);url=f"/api/code-remediation/S001/{task['id']}"
    first={'question_id':'B1','answer':'A','stage':'baseline'}
    assert client.post(url+'/submit',json=first).status_code==200
    assert [q['id'] for q in client.get(url).json()['questions']]==['B2']
    assert client.post(url+'/submit',json=first).json()['duplicate'] is True
    last={**first,'question_id':'B2'}
    assert client.post(url+'/submit',json=last).json()['task']['stage']=='training'
    assert client.post(url+'/submit',json=last).json()['duplicate'] is True
    assert len(app.state.tracker.data['records'])==2 and len(app.state.data_processor.records)==18


def test_mastered_student_has_no_unnecessary_remediation_task(tmp_path):
    app,request=application(tmp_path)
    app.state.model.get_student_mastery=lambda sid,kps,device:np.full(len(kps),.9)
    with pytest.raises(HTTPException) as error:diagnosis.start_code_remediation(request,1)
    assert error.value.status_code==409
