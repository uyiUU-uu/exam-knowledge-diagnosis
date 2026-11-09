"""
讲解场景批改入口
================================
与 grading/grader.py 的区别：本模块面向「单题讲解」场景，输入可能是拍照识别的
原始题目+学生作答，参考答案可能缺失（需 LLM 推导）。

复用 grading/objective_grader.py（确定性规则）与 grading/llm_client.py（语义判分）。
"""
from typing import Dict, Optional, Any, List

from grading.objective_grader import grade_objective, GradeResult, OBJECTIVE_TYPES
from grading.llm_client import LLMClient

# 题型映射（checker 的题型 -> objective_grader 的题型常量）
_QTYPE_MAP = {
    "judge": "judge",
    "choice": "single_choice",
    "fill": "fill",
}


def _to_question_dict(question_text: str, question_type: str,
                      reference_answer: Any, options: Optional[List[str]] = None) -> Dict:
    """构造 grade_objective 所需的 question dict。"""
    qtype = _QTYPE_MAP.get(question_type, question_type)
    q = {"id": "tutor_q", "type": qtype, "stem": question_text, "answer": reference_answer}
    if options:
        q["options"] = options
    return q


def _llm_grade(question_text: str, question_type: str, student_answer: str,
               llm_client: LLMClient) -> Dict[str, Any]:
    """LLM 语义判分（编程/简答/无参考答案场景）。"""
    system = ("你是严谨的 C 语言程序设计阅卷专家。请对学生作答打分，"
              "只输出 JSON：{\"correct\": 0或1, \"score\": 0.0~1.0, \"reason\": \"一句话依据\"}")
    user = (f"【题型】{question_type}\n【题目】\n{question_text}\n"
            f"【学生作答】\n{student_answer}\n\n请输出 JSON。")
    raw = llm_client._chat(system, user) if hasattr(llm_client, "_chat") else None
    if not raw:
        return {"correct": None, "score": 0.0, "reason": "LLM 判分失败", "needs_review": True}
    import re, json
    m = re.search(r"\{.*\}", raw, flags=re.S)
    if not m:
        return {"correct": None, "score": 0.0, "reason": "LLM 输出无法解析", "needs_review": True}
    try:
        data = json.loads(m.group(0))
        return {
            "correct": int(data.get("correct")) if data.get("correct") is not None else None,
            "score": max(0.0, min(1.0, float(data.get("score", 0.0)))),
            "reason": str(data.get("reason", "")),
            "needs_review": False,
        }
    except Exception:
        return {"correct": None, "score": 0.0, "reason": "LLM JSON 解析失败", "needs_review": True}


def _llm_derive_answer(question_text: str, question_type: str,
                       llm_client: LLMClient) -> Optional[str]:
    """无参考答案时，让 LLM 推导标准答案。"""
    system = "你是 C 语言程序设计专家。请给出下面这道题的标准答案，只输出答案本身，不要解释。"
    user = f"【题型】{question_type}\n【题目】\n{question_text}"
    raw = llm_client._chat(system, user) if hasattr(llm_client, "_chat") else None
    return raw.strip() if raw else None


def grade_question(question_text: str, question_type: str,
                   student_answer: str, reference_answer: Any = None,
                   options: Optional[List[str]] = None,
                   llm_client: Optional[LLMClient] = None) -> Dict[str, Any]:
    """
    讲解场景单题批改。

    Returns:
        {
            "correct": 1 | 0 | None,  # None=待人工
            "score": float,
            "reason": str,
            "needs_review": bool,
            "reference_answer": str,  # 实际使用的参考答案（可能由 LLM 推导）
            "method": "objective" | "llm",
        }
    """
    ref = reference_answer
    llm_available = llm_client is not None and llm_client.is_available()

    # 无参考答案时，LLM 推导
    if ref in (None, "") and llm_available:
        derived = _llm_derive_answer(question_text, question_type, llm_client)
        if derived:
            ref = derived

    # 客观题 + 有参考答案 -> 确定性规则
    if question_type in _QTYPE_MAP and ref not in (None, ""):
        q = _to_question_dict(question_text, question_type, ref, options)
        try:
            result: GradeResult = grade_objective(q, student_answer)
            return {
                "correct": result.correct,
                "score": result.score,
                "reason": result.detail or f"标准答案：{ref}",
                "needs_review": result.needs_review,
                "reference_answer": str(ref),
                "method": "objective",
            }
        except Exception:
            pass

    # 主观题或无参考答案 -> LLM 语义判分
    if llm_available:
        r = _llm_grade(question_text, question_type, student_answer, llm_client)
        r["reference_answer"] = str(ref) if ref not in (None, "") else ""
        r["method"] = "llm"
        return r

    # 完全降级：无法判分
    return {
        "correct": None,
        "score": 0.0,
        "reason": "无参考答案且未配置 LLM，无法自动判分",
        "needs_review": True,
        "reference_answer": str(ref) if ref not in (None, "") else "",
        "method": "unavailable",
    }
