"""
简答题评分细则规则判分
================================
对简答题按评分细则（rubric）逐维度判分：
- rule 维度（关键术语、答非所问、要点覆盖、篇幅）用可解释的文本规则给分，
  每条规则命中的要点与统计依据写入 note，教师复核时可逐条核对；
- manual 维度（概念表述、逻辑、步骤、举例、结论等）不给分，以「待人工复核」
  的形式进入复核队列，由教师按细则裁决。

规则只依赖题干、参考答案与要点列表，不做任何生成式推断；缺少参考要点时
返回 None 并把原因写进 note，绝不凭空给分。
"""

import re
from typing import Dict, List

from .code_analyzer import DimensionScore

_PUNCT = re.compile(r"[\s，。；、,.;:：！？!?（）()【】\[\]“”\"'‘’《》<>—\-…|/\\]+")

# C 语言课程简答题常见术语，用于「关键术语使用」维度的规则判分
_C_TERMS = ("指针", "地址", "数组", "函数", "循环", "递归", "结构体", "字符串", "变量",
            "数据类型", "内存", "参数", "返回值", "编译", "预处理", "宏", "文件",
            "运算符", "表达式", "语句", "库函数", "全局变量", "局部变量", "实参", "形参")


def key_points(question: Dict) -> List[str]:
    """参考要点：优先题目要点列表，其次按标点拆分参考答案。"""
    raw = question.get("key_points") or question.get("points")
    if isinstance(raw, list):
        points = [str(item).strip() for item in raw if str(item).strip()]
    elif isinstance(raw, str):
        points = [part for part in _PUNCT.split(raw) if part]
    else:
        points = []
    if not points:
        points = [part for part in _PUNCT.split(str(question.get("reference_answer") or ""))
                  if len(part) >= 2]
    return points


def _bigrams(text: str) -> set:
    clean = _PUNCT.sub("", text or "")
    if not clean:
        return set()
    return {clean[i:i + 2] for i in range(len(clean) - 1)} or {clean}


def _covered(point: str, answer: str) -> bool:
    """要点被覆盖：该要点过半二元字组在作答中出现"""
    grams = _bigrams(point)
    if not grams:
        return False
    return sum(1 for gram in grams if gram in answer) / len(grams) >= 0.5


def _overlap(answer: str, reference: str) -> float:
    answer_grams, reference_grams = _bigrams(answer), _bigrams(reference)
    if not answer_grams or not reference_grams:
        return 0.0
    return round(len(answer_grams & reference_grams) / len(answer_grams), 3)


def _length_rule(text: str):
    length = len(_PUNCT.sub("", text))
    if length < 5:
        return 0.2, f"有效作答仅 {length} 字，篇幅明显不足"
    if length < 15:
        return 0.6, f"有效作答 {length} 字，篇幅偏短"
    if length > 1200:
        return 0.8, f"有效作答 {length} 字，篇幅偏长"
    return 1.0, f"有效作答 {length} 字，篇幅与分值相称"


def _manual(dim, note: str) -> DimensionScore:
    return DimensionScore(dim.id, dim.name, dim.kp_ids, None, 1.0, "manual",
                          weight=dim.weight, note=note)


def score_short_answer(question: Dict, answer: str, dimensions) -> Dict[str, DimensionScore]:
    """按评分细则给简答题逐维度判分；manual 维度返回 None 待人工复核。"""
    text = (answer or "").strip()
    points = key_points(question)
    reference = "".join(points)
    results: Dict[str, DimensionScore] = {}
    for dim in dimensions:
        if dim.detect == "manual":
            results[dim.id] = _manual(dim, f"评分细则无法自动判定，需人工复核：{dim.description}")
            continue
        if dim.id == "D112":
            score, note = _length_rule(text)
        elif not points:
            results[dim.id] = _manual(dim, "题目未提供参考答案或要点，无法规则判分，转人工复核")
            continue
        elif dim.id == "D109":
            covered = sum(1 for point in points if _covered(point, text))
            score = round(covered / len(points), 3)
            note = f"要点覆盖 {covered}/{len(points)}"
        elif dim.id == "D102":
            terms = [term for term in _C_TERMS if term in reference]
            if not terms:
                results[dim.id] = _manual(dim, "参考要点中未提取到术语，转人工复核")
                continue
            hit = [term for term in terms if term in text]
            score = round(len(hit) / len(terms), 3)
            note = "命中术语：" + ("、".join(hit) if hit else "无")
        elif dim.id == "D108":
            overlap = _overlap(text, reference)
            score = 1.0 if overlap >= 0.2 or len(text) >= 40 else 0.3
            note = f"与参考要点字面重合度 {overlap}"
        else:
            results[dim.id] = _manual(dim, "该维度暂无自动规则，转人工复核")
            continue
        results[dim.id] = DimensionScore(dim.id, dim.name, dim.kp_ids, score, 1.0, "rule",
                                         weight=dim.weight, note=note)
    return results
