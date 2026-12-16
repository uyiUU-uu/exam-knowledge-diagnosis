"""pytest 公共配置：把项目根目录加入 sys.path，并提供知识图谱与成绩数据 fixture。"""

import os
import sys

import pytest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from data.data_processor import DataProcessor
from knowledge_graph.kg_builder import KnowledgeGraph


@pytest.fixture(autouse=True)
def isolate_environment(tmp_path, monkeypatch):
    """回归测试不读取本机的 .env 设置，也不调用外部服务。"""
    monkeypatch.setenv("AUTH_REQUIRED", "false")
    monkeypatch.setenv("DATA_BACKEND", "json")
    monkeypatch.setenv("CODE_RUNNER_ENABLED", "false")


@pytest.fixture(scope="session")
def kg():
    """构建好的 C 语言知识图谱（65 知识点 / 12 章节 / 121 前置边）"""
    graph = KnowledgeGraph()
    graph.build_graph()
    return graph


@pytest.fixture(scope="session")
def kg_edges_count(kg):
    """前置关系边总数"""
    return sum(len(kp.prerequisites) for kp in kg.nodes.values())


@pytest.fixture(scope="session")
def dp():
    """加载脱敏演示答题数据的数据处理器"""
    processor = DataProcessor(num_kp=65)
    csv_path = os.path.join(PROJECT_ROOT, "data", "c_exam_data.csv")
    if os.path.exists(csv_path):
        processor.load_from_csv(csv_path, kp_col="kp_ids")
    return processor


@pytest.fixture(autouse=True)
def isolate_grade_reports(tmp_path, monkeypatch):
    """测试不得写入生产的 data/grade_reports/。"""
    try:
        from api import server
    except Exception:      # 纯算法测试无需 api 依赖
        return
    monkeypatch.setattr(server, "GRADE_REPORTS_DIR", str(tmp_path / "grade_reports"),
                        raising=False)
