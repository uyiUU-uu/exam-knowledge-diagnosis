"""
试题与作答解析识别（方案阶段一 · 解析层）
================================
把学生的原始作答解析为统一的 Submission 数据模型，供判分层消费。

本期聚焦「结构化作答」（线上提交：question_id -> answer），做：
- 题号定位与题型识别（对照题库）；
- 作答基础清洗与置信度标记（空白、题号不存在、类型缺失）；
- 无法可靠识别的作答打 confidence 低分并标记，供判分层降级人工。

扫描件由 scan_engine 和 scanning API 识别，教师核对后转为本模块的
Submission 模型。这里不把 OCR 置信度当作成绩，也不自动纠正手写代码。
"""

from dataclasses import dataclass, field
from typing import List, Dict, Any, Optional, Callable


@dataclass
class SubmissionItem:
    """单题作答"""
    question_id: str
    qtype: Optional[str]        # 题型（查题库所得）；None 表示未识别
    answer: Any                 # 清洗后的作答
    found: bool = True          # 题目是否存在于题库
    confidence: float = 1.0     # 解析置信度 0~1
    note: str = ""


@dataclass
class Submission:
    """一份完整作答"""
    student_raw_id: str
    items: List[SubmissionItem] = field(default_factory=list)

    def unresolved(self) -> List[SubmissionItem]:
        """无法可靠识别的作答项"""
        return [it for it in self.items if (not it.found) or it.confidence < 1.0]


def _clean_answer(ans: Any) -> Any:
    """基础清洗：字符串去首尾空白；其余类型原样"""
    if isinstance(ans, str):
        return ans.strip()
    return ans


def parse_submission(student_raw_id: str,
                     answers: Dict[str, Any],
                     question_lookup: Callable[[str], Optional[Dict]]) -> Submission:
    """
    解析一份作答。
    answers: {question_id: answer}
    question_lookup(qid) -> question dict（含 'type'），未找到返回 None。
    """
    sub = Submission(student_raw_id=str(student_raw_id))
    for qid, raw_ans in answers.items():
        q = question_lookup(qid)
        ans = _clean_answer(raw_ans)
        if q is None:
            sub.items.append(SubmissionItem(
                question_id=qid, qtype=None, answer=ans,
                found=False, confidence=0.0, note="题号在题库中不存在"))
            continue
        confidence = 1.0
        note = ""
        if ans is None or (isinstance(ans, str) and ans == ""):
            confidence = 0.5
            note = "未作答（空白）"
        sub.items.append(SubmissionItem(
            question_id=qid, qtype=q.get("type"), answer=ans,
            found=True, confidence=confidence, note=note))
    return sub
