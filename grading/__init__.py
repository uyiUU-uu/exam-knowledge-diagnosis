"""
grading —— C语言试题自动批改子系统
================================
在「基于知识图谱的C语言考后薄弱知识点定位系统」上游新增的自动批改流水线，
对应《C语言试题自动批改系统实现方案》的阶段一~三，输出接入既有认知诊断（阶段四）。

模块构成：
- rubric.py            评分维度库（55 项，逐项绑定知识点；数据源优先 data/rubric.json）
- objective_grader.py  客观题批改（选择/判断/填空，确定性规则 + 等价答案集 + 低置信度降级）
- data/exam_bank.py    扩充题库（填空/判断/编程/简答，含标准答案与测试用例）
- code_analyzer.py     编程题静态分析（正则/启发式，本期替代动态评测）
- llm_client.py        LLM 语义判分客户端（可插拔骨架，第二期接入云 API）
- dimension_mapper.py  维度级得分 -> 知识点映射（对接 knowledge_graph）
- answer_parser.py     试题与作答解析识别（结构化作答）
- sanitizer.py         内容安全过滤（危险代码 / 提示注入 / 异常字符，仅标记降级）
- screener.py          单卷卷面体检（空白率 / 无意义作答 / 异常长度 / 题号缺失）
- review_queue.py      人工复核队列（JSON 持久化，支持裁决与回流）
- regression.py        客观题回归集验证（支撑「客观题 100%」指标）
- grader.py            统一入口：原始作答 -> 判分结果 -> AnswerRecord
"""

__version__ = "0.2.0"

from .rubric import (
    RubricDimension, RUBRIC, all_dimensions, get_dimension,
    dimensions_for, dimensions_by_category, rubric_stats,
)
from .objective_grader import grade_objective, GradeResult
from .code_analyzer import analyze_code, DimensionScore
from .dimension_mapper import dims_to_kp_mastery, build_answer_record
from .answer_parser import parse_submission, Submission
from .llm_client import LLMClient, LLMConfig
from .grader import Grader, grade
from .sanitizer import scan_text, scan_answer, scan_submission
from .screener import screen_items
from . import review_queue
from .regression import run_objective_regression

__all__ = [
    "RubricDimension", "RUBRIC", "all_dimensions", "get_dimension",
    "dimensions_for", "dimensions_by_category", "rubric_stats",
    "grade_objective", "GradeResult",
    "analyze_code", "DimensionScore",
    "dims_to_kp_mastery", "build_answer_record",
    "parse_submission", "Submission",
    "LLMClient", "LLMConfig",
    "Grader", "grade",
    "scan_text", "scan_answer", "scan_submission",
    "screen_items", "review_queue", "run_objective_regression",
]
