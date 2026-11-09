"""pytest 公共配置：将项目根目录加入 sys.path，提供公共 fixture"""

import sys
import os

import pytest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from knowledge_graph.kg_builder import KnowledgeGraph
from data.data_processor import DataProcessor


@pytest.fixture(autouse=True)
def isolate_model_credentials(tmp_path, monkeypatch):
    """Never let regression tests load this computer's saved model credentials.

    Individual tests may replace this path or inject fake keys explicitly. The
    empty per-test path also prevents pytest tracebacks from exposing real keys.
    """
    from tutor import runtime
    # Regression tests explicitly opt into authentication or PostgreSQL when needed;
    # do not inherit this computer's production .env settings.
    monkeypatch.setenv('AUTH_REQUIRED', 'false')
    monkeypatch.setenv('DATA_BACKEND', 'json')
    monkeypatch.setattr(runtime, "PATH", str(tmp_path / "isolated_model_config.json"))
    for field in runtime.FIELDS:
        monkeypatch.setenv(field, '')
    monkeypatch.setenv("GRADING_LLM_API_KEY", '')


@pytest.fixture(scope="session")
def kg():
    """构建好的 C 语言知识图谱（65 知识点 / 12 章节 / 121 前置边）"""
    g = KnowledgeGraph()
    g.build_graph()
    return g


@pytest.fixture(scope="session")
def kg_edges_count(kg):
    """前置关系边总数"""
    return sum(len(kp.prerequisites) for kp in kg.nodes.values())


@pytest.fixture(scope="session")
def dp():
    """加载合成 C 语言考试演示数据的数据处理器（75600 条）"""
    processor = DataProcessor(num_kp=65)
    csv_path = os.path.join(PROJECT_ROOT, 'data', 'c_exam_data.csv')
    if os.path.exists(csv_path):
        processor.load_from_csv(csv_path, kp_col='kp_ids')
    return processor


@pytest.fixture(autouse=True)
def isolate_grade_reports(tmp_path, monkeypatch):
    """测试一律不得写入生产的 data/grade_reports/。

    历史缺陷：_build_class_excel / _gen_grade_report_html 原先用 __file__ 就地硬算输出目录，
    而 test_grade_batch_sync_summary 等直接调用 _grade_batch_sync，
    于是每跑一次 pytest 就往真实的 data/grade_reports/ 落一份 class_grade_<ts>.xlsx
    （已用对照实验证实：跑测试前 6 份 → 跑完变 7 份）。
    这里统一把 api.server.GRADE_REPORTS_DIR 重定向到临时目录，生产行为不受影响。
    """
    try:
        from api import server
    except Exception:      # 个别纯算法测试无需 api 依赖
        return
    monkeypatch.setattr(server, "GRADE_REPORTS_DIR", str(tmp_path / "grade_reports"),
                        raising=False)
