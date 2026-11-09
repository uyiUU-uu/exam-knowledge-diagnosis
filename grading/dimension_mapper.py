"""
维度级得分 -> 知识点映射（对接既有认知诊断）
================================
把批改子系统产出的「维度级得分 / 客观题判分」转换为两层结果：

1. AnswerRecord 级（对接现有 DataProcessor.add_record 与认知诊断模型）：
   一道题一条记录 (question_raw_id, kp_ids, correct)，correct 为 0/1。

2. 知识点掌握度级（增强分析，供阶段四报告）：
   把一道题的所有维度得分按 kp_id 加权聚合，得到每个知识点的连续掌握度(0~1)，
   比单纯 0/1 更细粒度，可用于「薄弱知识点定位」的增强证据。

映射规则：
- 编程题：维度自带 kp_ids（见 rubric），按 weight 聚合到各知识点。
- 简答题：维度 kp_ids 为空，归属由题目自身 kp_id 决定（fallback_kp_id）。
- 客观题：correct(0/1) 直接挂到题目 kp_id。
"""

from dataclasses import dataclass, field
import math
from numbers import Real
from typing import List, Dict, Optional

from .code_analyzer import DimensionScore
from .rubric import dimensions_for, get_dimension, TYPE_PROGRAMMING, TYPE_SHORT_ANSWER

# 编程题/主观题 overall -> correct 的阈值
DEFAULT_PASS_THRESHOLD = 0.6


def valid_score(value) -> bool:
    """评分必须是真实的有限数值；不截断、不把缺失/非法值当成零分。"""
    return (isinstance(value, Real) and not isinstance(value, bool)
            and math.isfinite(value) and 0.0 <= value <= 1.0)


def _valid_weight(value) -> bool:
    return (isinstance(value, Real) and not isinstance(value, bool)
            and math.isfinite(value) and value > 0)


def scoring_completeness(dim_scores: Dict[str, DimensionScore], required_dimensions,
                         verified_core_ids=()) -> Dict:
    """量规覆盖率与核心证据门槛，与已判维度的临时平均分分开。

    默认全部量规维度必需。核心逻辑维度还需沙箱、LLM 或人工证据，静态近似
    可以展示但不能生成正式成绩/诊断记录。
    """
    required = list(required_dimensions)
    missing, invalid, unverified = [], [], []
    scored_weight = 0.0
    for dim in required:
        ds = dim_scores.get(dim.id)
        if ds is None or ds.score is None:
            missing.append(dim.id)
            continue
        if not valid_score(ds.score) or not _valid_weight(ds.weight):
            invalid.append(dim.id)
            continue
        scored_weight += dim.weight
        if dim.id in verified_core_ids and (ds.approximated or ds.method not in ("sandbox", "llm", "manual")):
            unverified.append(dim.id)
    scored_count = len(required) - len(missing) - len(invalid)
    total_weight = sum(dim.weight for dim in required)
    return {
        "required_dims": len(required), "scored_dims": scored_count,
        "coverage": round(scored_count / len(required), 4) if required else 0.0,
        "weight_coverage": round(scored_weight / total_weight, 4) if total_weight else 0.0,
        "missing_dimensions": missing, "invalid_dimensions": invalid,
        "unverified_core_dimensions": unverified,
        "complete": bool(required) and not (missing or invalid or unverified),
    }


@dataclass
class KPMastery:
    """单个知识点的掌握度（连续值，增强分析用）"""
    kp_id: int
    score: float                # 0~1 加权掌握度
    weight: float               # 累计权重（证据量）
    source_dims: List[str] = field(default_factory=list)   # 贡献的维度 id

    def to_dict(self) -> Dict:
        return {"kp_id": self.kp_id, "score": round(self.score, 4),
                "weight": round(self.weight, 3), "source_dims": self.source_dims}


# ==================== 知识点聚合 ====================

def dims_to_kp_mastery(dim_scores: Dict[str, DimensionScore],
                       fallback_kp_id: Optional[int] = None,
                       allowed_kp_ids: Optional[List[int]] = None) -> Dict[int, KPMastery]:
    """
    把一道题的维度级得分按知识点加权聚合。
    维度 kp_ids 为空时归入 fallback_kp_id（简答题场景）。
    """
    acc: Dict[int, Dict] = {}
    allowed = set(allowed_kp_ids) if allowed_kp_ids is not None else None

    def add(kp: int, score: float, weight: float, dim_id: str):
        e = acc.setdefault(kp, {"num": 0.0, "den": 0.0, "dims": []})
        e["num"] += score * weight
        e["den"] += weight
        e["dims"].append(dim_id)

    for dim_id, ds in dim_scores.items():
        if not valid_score(ds.score) or not _valid_weight(ds.weight):
            continue
        kps = ds.kp_ids if ds.kp_ids else (
            list(allowed_kp_ids) if allowed_kp_ids is not None else
            ([fallback_kp_id] if fallback_kp_id is not None else []))
        w = ds.weight
        for kp in kps:
            if allowed is None or kp in allowed:
                add(kp, ds.score, w, dim_id)

    out: Dict[int, KPMastery] = {}
    for kp, e in acc.items():
        score = e["num"] / e["den"] if e["den"] else 0.0
        out[kp] = KPMastery(kp, score, e["den"], e["dims"])
    return out


def merge_kp_mastery(target: Dict[int, KPMastery],
                     source: Dict[int, KPMastery]) -> Dict[int, KPMastery]:
    """跨题合并知识点掌握度（按权重加权平均）"""
    for kp, m in source.items():
        if kp in target:
            t = target[kp]
            total_w = t.weight + m.weight
            t.score = (t.score * t.weight + m.score * m.weight) / total_w if total_w else 0.0
            t.weight = total_w
            t.source_dims = t.source_dims + m.source_dims
        else:
            target[kp] = KPMastery(kp, m.score, m.weight, list(m.source_dims))
    return target


# ==================== AnswerRecord 转换（对接现有认知诊断） ====================

def collect_question_kps(question: Dict,
                         dim_scores: Optional[Dict[str, DimensionScore]] = None) -> List[int]:
    """仅题目明确考察的 KP 可进入诊断，不能把通用量规全部绑定过来。

    有 kp_id/kp_ids 时以题目声明为准；否则仅由显式 rubric_ids/rubric_focus
    推导。dim_scores 参数保留兼容，但评分维度的存在本身不代表题目考察该 KP。
    """
    kps: List[int] = []

    def add(value):
        if isinstance(value, bool):
            return
        try:
            kp = int(value)
        except (TypeError, ValueError, OverflowError):
            return
        if (isinstance(value, Real) and value != kp) or kp <= 0:
            return
        if kp not in kps:
            kps.append(kp)

    add(question.get("kp_id"))
    explicit = question.get("kp_ids")
    if isinstance(explicit, (list, tuple, set)):
        for kp in explicit:
            add(kp)
    if not kps:
        rubric_ids = question.get("rubric_ids") or question.get("rubric_focus") or []
        if isinstance(rubric_ids, (list, tuple, set)):
            for dim_id in rubric_ids:
                dim = get_dimension(str(dim_id))
                if dim is not None:
                    for kp in dim.kp_ids:
                        add(kp)
    return kps


def weighted_average(dim_scores: Dict[str, DimensionScore]) -> Optional[float]:
    """全部已判维度的加权平均（0~1）

    修复：原先「无任何已判维度」时返回 0.0，导致调用方（grader.py 简答题分支）
    把「未判分」当成「得了 0 分」，再经尺度映射后变成 14 分并写入 AnswerRecord(correct=0)。
    即 LLM 未配置/超时/返回格式异常时，学生会静默背一个错误的低分，且不会进入人工复核。
    现改为返回 None 明确表示「未判分」，由调用方决定转人工。
    """
    scored = [ds for ds in dim_scores.values() if valid_score(ds.score) and _valid_weight(ds.weight)]
    if not scored:
        return None
    total_w = sum(ds.weight for ds in scored)
    return sum(ds.score * ds.weight for ds in scored) / total_w


def programming_overall(dim_scores: Dict[str, DimensionScore]) -> Optional[float]:
    """编程题综合得分：以逻辑正确性(D003)为决定性门槛。
    功能是否实现题意是评分的核心，其余维度（结构/风格/安全性）作次要加权：
    overall = 其余维度加权平均 × (0.2 + 0.8 × 逻辑正确性分)。

    无任何有效判分时返回 None（未判分），调用方据此转人工，不得当成 0 分处理。
    """
    scored = [ds for ds in dim_scores.values() if valid_score(ds.score) and _valid_weight(ds.weight)]
    if not scored:
        return None
    logic = dim_scores.get("D003")
    if logic is None or not valid_score(logic.score):
        return None
    logic_score = logic.score
    others = {ds.dim_id: ds for ds in scored if ds.dim_id != "D003"}
    other_avg = weighted_average(others)
    if other_avg is None:      # 所有非逻辑维度都未判分且仅靠 D003 不足以下结论
        return None
    return other_avg * (0.2 + 0.8 * logic_score)


def build_answer_record(student_raw_id: str, question: Dict, correct: int,
                        dim_scores: Optional[Dict[str, DimensionScore]] = None) -> Dict:
    """
    构造一条 add_record 可用的记录：
    {student_raw_id, question_raw_id, kp_ids, correct}
    """
    kps = collect_question_kps(question, dim_scores)
    # 维度证据保留连续标签，避免把同一道题中所有知识点都压成一个对/错。
    kp_scores = ({str(kp): mastery.score for kp, mastery in
                  dims_to_kp_mastery(dim_scores, question.get("kp_id"), kps).items()}
                 if dim_scores is not None else {str(kp): float(correct) for kp in kps})
    return {
        "student_raw_id": str(student_raw_id),
        "question_raw_id": str(question.get("id", "")),
        "kp_ids": kps,
        "correct": int(correct),
        "kp_scores": kp_scores,
    }


def programming_record(student_raw_id: str, question: Dict,
                       dim_scores: Dict[str, DimensionScore],
                       threshold: float = DEFAULT_PASS_THRESHOLD) -> Optional[Dict]:
    """编程题 -> AnswerRecord（overall 阈值化为 0/1）

    未判分（None）时返回 None，由调用方转人工复核，避免把「未判」当成「0 分」入库。
    """
    if (not collect_question_kps(question) or
            not scoring_completeness(dim_scores, dimensions_for(TYPE_PROGRAMMING), ("D003",))["complete"]):
        return None
    overall = programming_overall(dim_scores)
    if overall is None:
        return None
    return build_answer_record(student_raw_id, question, 1 if overall >= threshold else 0, dim_scores)


def short_answer_record(student_raw_id: str, question: Dict, overall: float,
                        threshold: float = DEFAULT_PASS_THRESHOLD,
                        dim_scores: Optional[Dict[str, DimensionScore]] = None) -> Optional[Dict]:
    """简答题 -> AnswerRecord（overall 阈值化为 0/1）"""
    if (not collect_question_kps(question) or not valid_score(overall) or dim_scores is None or
            not scoring_completeness(dim_scores, dimensions_for(TYPE_SHORT_ANSWER))["complete"]):
        return None
    return build_answer_record(student_raw_id, question, 1 if overall >= threshold else 0, dim_scores)


def objective_record(student_raw_id: str, question: Dict, grade_result) -> Optional[Dict]:
    """客观题 -> AnswerRecord（correct 直接取判分结果；待人工题默认不计入）"""
    if grade_result.correct is None or not collect_question_kps(question):
        return None
    correct = grade_result.correct
    return build_answer_record(student_raw_id, question, correct)
