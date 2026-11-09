"""
FastAPI后端接口 - 重构版
==========================
路由已拆分到 api/routers/ 下：
- kg.py: 知识图谱
- diagnosis.py: 诊断/推荐/处方
- grading.py: 自动批改/考试/复核/题库
- exam.py: 考试会话/试卷/作业/自动组卷
- training.py: 训练/上传/图谱重建
- tutor.py: AI 智能讲解（原有）
"""

import sys
import os
import threading
from contextlib import asynccontextmanager

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(PROJECT_ROOT)

# Compose 会注入环境变量；本地直接运行 uvicorn 时也读取项目 .env。
# 否则注册可以写入账号，但登录会因 AUTH_TOKEN_SECRET 缺失而失败。
from dotenv import load_dotenv
load_dotenv(os.path.join(PROJECT_ROOT, ".env"), override=False)

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

# 核心模块导入
from knowledge_graph.kg_builder import KnowledgeGraph
from model.diagnosis_model import CognitiveDiagnosisModel
from data.data_processor import DataProcessor
from model.trainer import ModelTrainer
from utils.data_validation import parse_kp_ids, validate_upload_df, _pick_column
from utils.analysis import build_root_cause_analysis, build_learning_path
from utils.report_generator import generate_student_report
from utils.error_patterns import (get_error_patterns, get_error_patterns_resolved,
                                  resolve_practices, ladder_status)
from utils.question_bank import get_questions, get_question_by_id, bank_stats
from utils import item_master
from utils import item_stats
from utils import exposure_log
from utils import recommender
from utils import paper_bank
from utils.auto_paper import generate_paper
from utils.progress_tracker import tracker
from utils.homework_manager import hw_manager
from utils.grade_store import grade_store
from utils.exam_sessions import exam_sessions
from data import exam_bank
from utils.enhanced import build_profile, explain_kp, detect_anomalies, mastery_delta
from grading.grader import Grader
from grading.rubric import rubric_stats, all_dimensions, reload_rubric
from grading import review_queue
from grading.screener import screen_items
from grading.sanitizer import scan_submission
from grading.regression import run_objective_regression
from grading.dimension_mapper import collect_question_kps
from data.exam_bank import get_exam_questions, exam_bank_stats
from api.routers.tutor import router as tutor_router
from api.routers.auth import router as auth_router
from api.routers import kg, diagnosis, grading, exam, training, practice
from utils.storage_config import storage_status
from utils.diagnosis_state import active_bundle, fingerprint
from starlette.requests import Request

DIAGNOSIS_DATA_DIR = os.path.join(PROJECT_ROOT, 'data')


# ==================== 全局状态变量 ====================
_train_lock = threading.Lock()
_training_jobs: dict = {}
_current_job_id: str = None
_grade_jobs: dict = {}
_grade_jobs_lock = threading.Lock()
GRADE_JOB_KEEP = 20
_grade_lock = threading.Lock()

# 只读结果缓存
_student_cache = {"dp": None, "sig": None, "val": None}
_class_mastery_cache = {"model": None, "dp": None, "sig": None, "val": None}

# 批改产物目录
GRADE_REPORTS_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "grade_reports")


def load_state_dict_compat(net, model_path: str, num_students: int, device: str = 'cpu',
                           expected_student_map=None, expected_question_map=None) -> bool:
    """兼容加载训练权重；维度/格式不匹配时跳过而非抛异常。"""
    if not os.path.exists(model_path):
        print("[启动] 未找到训练好的模型，使用初始化模型")
        return False
    try:
        import torch
        ckpt = torch.load(model_path, map_location=device, weights_only=True)
    except Exception as e:
        print(f"[启动] 权重文件读取失败（{type(e).__name__}: {e}），使用初始化模型")
        return False

    state = ckpt.get("state_dict") if isinstance(ckpt, dict) and "state_dict" in ckpt else ckpt
    if expected_student_map is not None:
        if not isinstance(ckpt, dict) or ckpt.get('student_map') != expected_student_map or ckpt.get('question_map') != expected_question_map:
            print('[启动] 权重缺少可验证的编号映射，等待重新训练')
            return False
    if not isinstance(state, dict) or not state:
        print("[启动] 权重格式异常，使用初始化模型")
        return False

    w = state.get("student_embedding.weight")
    if w is not None and tuple(w.shape)[0] != num_students + 1:
        print(f"[启动] 权重与当前数据不匹配（权重 {tuple(w.shape)[0] - 1} 人 vs 数据 {num_students} 人），"
              f"已跳过加载，将自动触发后台重建")
        return False

    try:
        adjacency = state.get('kp_attention.adjacency')
        if adjacency is not None and (adjacency.shape != net.kp_attention.adjacency.shape or
                                     not torch.allclose(adjacency, net.kp_attention.adjacency, atol=1e-6)):
            print('[启动] 权重图谱版本不匹配，等待重建')
            return False
        net.load_state_dict(state)
        print(f"[启动] 已加载训练好的模型: {model_path}")
        return True
    except Exception as e:
        print(f"[启动] 权重加载失败（{type(e).__name__}: {str(e)[:160]}），使用初始化模型")
        return False


def _init_app_state(app: FastAPI):
    """初始化应用状态：知识图谱 + 数据 + 模型"""
    global _current_job_id
    # 切库前先暴露就绪状态。postgres 模式未完成迁移时拒绝启动，避免数据静默回落到 JSON。
    app.state.storage_status = storage_status()
    if app.state.storage_status["mode"] == "postgres" and not app.state.storage_status["ready"]:
        raise RuntimeError("PostgreSQL 存储未就绪：" + app.state.storage_status["message"])
    app.state.diagnosis_data_dir = DIAGNOSIS_DATA_DIR
    bundle = active_bundle(DIAGNOSIS_DATA_DIR)

    # 1. 构建C语言知识图谱
    kg = KnowledgeGraph()
    kg_state = str(bundle[0] / 'kg.json') if bundle else os.path.join(DIAGNOSIS_DATA_DIR, 'kg_state.json')
    if os.path.exists(kg_state) and kg.load_from_file(kg_state):
        print(f"[启动] 已从 {kg_state} 恢复知识图谱: {len(kg.nodes)}个知识点")
    else:
        if bundle:
            raise RuntimeError('已发布版本的知识图谱无效，拒绝覆盖该版本')
        kg.build_graph()
        kg.save_to_file(kg_state)
        print(f"[启动] C语言知识图谱构建完成: {len(kg.nodes)}个知识点，已持久化")

    # 2. 初始化数据处理器
    data_processor = DataProcessor(num_kp=kg.max_id)
    data_csv = os.path.join(DIAGNOSIS_DATA_DIR, 'c_exam_data.csv')
    if bundle:
        import json
        data_processor = DataProcessor.from_dict(json.loads((bundle[0] / 'dataset.json').read_text(encoding='utf-8')))
        if fingerprint(data_processor.to_dict()) != bundle[1]['data_revision'] or fingerprint(kg.to_dict()) != bundle[1]['graph_revision']:
            raise RuntimeError('诊断版本校验失败，数据或图谱与模型不一致')
    elif os.path.exists(data_csv):
        data_processor.load_from_csv(data_csv, kp_col='kp_ids')
        data_processor.source_type = 'synthetic'
        print(f"[启动] 已加载C语言考试数据："
              f"{len(data_processor.records)} 条记录，{len(data_processor.student_map)} 名学生")
    else:
        data_processor.generate_mock_data(
            num_students=100, num_questions=50, kp_ids=kg.get_all_kp_ids())
        data_processor.source_type = 'synthetic'
        print(f"[启动] 未检测到成绩数据，已生成演示数据："
              f"{len(data_processor.records)} 条记录")

    # 3. 加载模型
    num_students = len(data_processor.student_map)
    model_path = str(bundle[0] / 'model.pth') if bundle else os.path.join(PROJECT_ROOT, 'model', 'best_model.pth')
    model = CognitiveDiagnosisModel(
        num_students=num_students,
        num_kp=kg.max_id,
        embed_dim=bundle[1]['model_config']['embed_dim'] if bundle else 64,
        adjacency_matrix=kg.adjacency_matrix,
        dropout=bundle[1]['model_config']['dropout'] if bundle else 0.35,
        use_knowledge_attention=bundle[1]['model_config']['use_knowledge_attention'] if bundle else True,
        num_questions=bundle[1]['model_config']['num_questions'] if bundle else 0,
        question_aggregation=bundle[1]['model_config']['question_aggregation'] if bundle else 'mean',
    )
    weights_loaded = load_state_dict_compat(model, model_path, num_students, 'cpu',
                                            data_processor.student_map, data_processor.question_map)
    model.to('cpu')
    model.eval()

    # 4. 学生数维度自检
    expected_dim = num_students + 1
    actual_dim = model.student_embedding.num_embeddings
    if actual_dim != expected_dim:
        print(f"[严重] 模型学生嵌入维度({actual_dim}) != 数据学生数+1({expected_dim})，"
              f"诊断结果不可用，请等待后台重建任务完成")
    else:
        print(f"[启动] 学生数维度自检通过: {num_students} 名学生, 嵌入维度 {actual_dim} (padding_idx=0)")

    # 5. 初始化其他组件
    grader = Grader()

    # AI 讲解用 LLM
    from grading.llm_client import LLMClient, LLMConfig
    api_key = os.environ.get("TUTOR_LLM_API_KEY") or os.environ.get("GRADING_LLM_API_KEY")
    base_url = os.environ.get("TUTOR_LLM_BASE_URL") or os.environ.get("GRADING_LLM_BASE_URL", "https://api.deepseek.com/v1")
    model_name = os.environ.get("TUTOR_LLM_MODEL") or os.environ.get("GRADING_LLM_MODEL", "deepseek-chat")
    if not api_key:
        tutor_llm = LLMClient(LLMConfig(api_key=None))
    else:
        tutor_llm = LLMClient(LLMConfig(api_key=api_key, base_url=base_url, model=model_name))

    # 存入 app.state
    from utils.progress_tracker import tracker
    from utils.grade_store import grade_store
    from utils.exam_sessions import exam_sessions
    from utils import item_master, item_stats, exposure_log, recommender
    from utils import paper_bank
    from data import exam_bank

    app.state.kg = kg
    app.state.model = model
    app.state.data_processor = data_processor
    app.state.device = 'cpu'
    app.state.model_ready = weights_loaded
    app.state._data_mutation_revision = 0
    app.state.model_update_pending = not weights_loaded
    app.state.model_metadata = dict(bundle[1]) if bundle else {
        'version': 'legacy-unversioned', 'trained_at': None, 'record_count': len(data_processor.records),
        'source_type': data_processor.source_type, 'ready': weights_loaded, 'stale': False,
        'mapping_verified': False}
    pending_path = os.path.join(DIAGNOSIS_DATA_DIR, 'diagnosis_pending.json')
    if os.path.isfile(pending_path):
        import json
        with open(pending_path, encoding='utf-8') as pending_file:
            pending_value = json.load(pending_file)
        base_version = pending_value.get('_base_model_version')
        if base_version is None or base_version == app.state.model_metadata['version']:
            pending = DataProcessor.from_dict(pending_value)
            # Existing IDs must keep their meaning while additional evidence awaits retraining.
            for name in ('student_map', 'question_map'):
                active_map, pending_map = getattr(data_processor, name), getattr(pending, name)
                if any(pending_map.get(key) != value for key, value in active_map.items()):
                    raise RuntimeError('待训练证据的编号映射与当前模型不一致')
            if pending.num_kp != kg.max_id:
                raise RuntimeError('待训练证据与当前知识图谱不一致')
            app.state.data_processor = pending
            app.state.model_metadata['stale'] = True
            app.state.model_update_pending = True
            app.state._data_mutation_revision = 1
        else:
            print('[启动] 忽略旧诊断版本遗留的待训练快照')
    app.state.grader = grader
    app.state.tutor_kg = kg
    app.state.tutor_llm = tutor_llm
    # JSON 是安全默认值；postgres 模式使用同一组业务方法的仓储实现。
    if app.state.storage_status["mode"] == "postgres":
        from utils.postgres_grade_store import create_grade_store
        from utils.postgres_exam_sessions import create_exam_session_store
        from utils.postgres_progress_tracker import create_progress_tracker
        from utils.postgres_homework_manager import create_homework_manager
        from utils.postgres_review_queue import create_review_queue
        app.state.grade_store = create_grade_store(os.environ["DATABASE_URL"])
        app.state.exam_sessions = create_exam_session_store(os.environ["DATABASE_URL"])
        app.state.tracker = create_progress_tracker(os.environ["DATABASE_URL"])
        app.state.hw_manager = create_homework_manager(os.environ["DATABASE_URL"])
        app.state.review_queue = create_review_queue(os.environ["DATABASE_URL"])
        grader.review_backend = app.state.review_queue
    else:
        app.state.grade_store = grade_store
        app.state.exam_sessions = exam_sessions
        app.state.tracker = tracker
    app.state.item_master = item_master
    app.state.item_stats = item_stats
    app.state.exposure_log = exposure_log
    app.state.recommender = recommender
    if app.state.storage_status["mode"] != "postgres":
        app.state.review_queue = review_queue
    app.state.paper_bank = paper_bank
    app.state.exam_bank = exam_bank
    if app.state.storage_status["mode"] != "postgres":
        app.state.hw_manager = hw_manager

    # 后台训练相关
    app.state._train_lock = _train_lock
    app.state._training_jobs = _training_jobs
    app.state._current_job_id = _current_job_id
    app.state._grade_jobs = _grade_jobs
    app.state._grade_jobs_lock = _grade_jobs_lock

    if not weights_loaded:
        # 自愈：用当前数据重新训练
        print("[启动] 未加载到可用权重，已触发后台训练任务，完成后将自动切换新模型")
        from api.routers.training import _start_rebuild_job
        if data_processor and len(data_processor.records):
            _start_rebuild_job(Request({'type': 'http', 'app': app}), "启动自检：无可用的训练权重")

    return True


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期：启动时初始化，关闭时清理"""
    _init_app_state(app)
    yield


app = FastAPI(title="C语言考后薄弱知识点诊断系统", version="1.0.0", lifespan=lifespan)

_cors_origins = [origin.strip() for origin in os.environ.get(
    "CORS_ALLOW_ORIGINS", "http://127.0.0.1:8001,http://localhost:8001").split(",") if origin.strip()]
app.add_middleware(
    CORSMiddleware,
    # 成绩、作答和图片都属于教育数据；生产环境必须通过环境变量显式添加前端域名。
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Serve frontend static files
frontend_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "frontend")
app.mount("/frontend", StaticFiles(directory=frontend_dir, html=True), name="frontend")

# 注册路由
app.include_router(tutor_router, prefix="/api/tutor")
app.include_router(auth_router)
app.include_router(kg.router)
app.include_router(diagnosis.router)
app.include_router(grading.router)
from api.routers import scanning
app.include_router(scanning.router)
from api.routers import paper_check
app.include_router(paper_check.router)
app.include_router(exam.router)
app.include_router(practice.router)
app.include_router(training.router)
from api.routers import integration
app.include_router(integration.router)


@app.get("/")
def root():
    return {"message": "C语言考后薄弱知识点诊断系统 API", "docs": "/docs"}


@app.get("/api/system/storage-status")
def system_storage_status():
    """供部署检查页/监控读取；不返回数据库地址或任何凭据。"""
    return app.state.storage_status


# ==================== 向后兼容：测试依赖的函数重新导出 ====================
# 这些函数已迁移到各 router 模块，这里重新导出以保持测试兼容
from utils.student_id import resolve_raw_student_id, parse_student_id, resolve_sid
from api.routers.grading import _parse_batch_csv, _grade_batch_sync, _run_grade_batch_job
from api.routers.training import _start_rebuild_job
from api.routers.exam import _build_session_diagnosis, _session_mastery
from api.routers.grading import _build_class_excel, _gen_grade_report_html, _esc_html, _safe_filename
from api.routers.grading import get_grader, get_grade_store, get_exam_sessions, get_tracker
from api.routers.grading import get_grader, get_grade_store, get_exam_sessions, get_tracker
from api.routers.diagnosis import _get_mastery_map, _get_class_mastery_matrix, _build_stages
from api.routers.grading import collect_question_kps, parse_student_id as _parse_student_id
from utils.student_id import resolve_sid as _resolve_sid

# 内部调用兼容旧脚本/单元测试；HTTP 请求始终走有鉴权的 integration router。
from fastapi import HTTPException
from api.routers.integration import _csv_download


def integration_template(request=None):
    return integration.integration_template(request) if request is not None else integration.template_response()


def integration_records_export(student_id=None, request=None):
    if request is not None:
        return integration.integration_records_export(request, student_id)
    processor = globals().get("data_processor", getattr(app.state, "data_processor", None))
    return integration.records_response(processor, student_id)


def integration_scores_export(student_id=None, include_mastery=True, request=None):
    if request is not None:
        return integration.integration_scores_export(request, student_id, include_mastery)
    processor = globals().get("data_processor", getattr(app.state, "data_processor", None))
    graph = globals().get("kg", getattr(app.state, "kg", None))
    if not hasattr(graph, "get_all_kp_ids"):
        graph = getattr(app.state, "kg", None)
    net = globals().get("model", getattr(app.state, "model", None))
    return integration.scores_response(processor, graph, net, getattr(app.state, "device", "cpu"),
                                       student_id, include_mastery)

# 复核队列相关
from grading import review_queue

# 导出供测试使用
__all__ = [
    'resolve_raw_student_id',
    'parse_student_id',
    'resolve_sid',
    '_parse_batch_csv',
    '_grade_batch_sync',
    '_run_grade_batch_job',
    '_start_rebuild_job',
    '_build_session_diagnosis',
    '_session_mastery',
    '_build_class_excel',
    '_gen_grade_report_html',
    '_esc_html',
    '_safe_filename',
    'get_grader',
    'get_grade_store',
    'get_exam_sessions',
    'get_tracker',
    '_get_mastery_map',
    '_get_class_mastery_matrix',
    '_build_stages',
    'collect_question_kps',
    '_parse_student_id',
    '_resolve_sid',
    'review_queue',
]


if __name__ == "__main__":
    import uvicorn
    API_PORT = int(os.getenv("API_PORT", "8001"))
    API_HOST = os.getenv("API_HOST", "0.0.0.0")
    print(f"[启动] 后端 API 监听 {API_HOST}:{API_PORT}")
    uvicorn.run(app, host=API_HOST, port=API_PORT)
