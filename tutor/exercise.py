"""
配套练习与错解引导
================================
为讲解知识点生成 2-3 道练习题，并支持错解引导（答错时分步提示，不直接给答案）。

练习来源：exam_bank（按 kp_id 匹配）-> tutor_kp_scripts 内联例题 -> 通用模板
"""
from typing import List, Dict, Optional, Any

from data.exam_bank import EXAM_QUESTIONS, get_exam_question_by_id
from grading.objective_grader import grade_objective, GradeResult, OBJECTIVE_TYPES
from tutor.explainer import get_preset_script

# 错解引导话术模板：按题型给出分层提示
_GUIDANCE_TEMPLATES = {
    "judge": [
        "先回顾一下题目涉及的核心概念，它的定义是什么？",
        "再想想这个说法在什么情况下成立、什么情况下不成立？",
        "提示：注意区分相似概念的边界条件。",
    ],
    "choice": [
        "先排除明显错误的选项，再比较剩余选项的差异。",
        "回忆一下相关概念的精确定义，哪个选项最符合？",
        "提示：注意选项中的绝对化表述（总是/一定/从不）。",
    ],
    "fill": [
        "先确定题目考查的是哪个知识点，相关的关键字是什么？",
        "回忆一下这个知识点的语法格式或典型值。",
        "提示：注意单位、进制和符号。",
    ],
    "programming": [
        "先明确题目的输入输出要求，再设计算法步骤。",
        "检查边界条件（空输入、单元素、最大值）是否处理。",
        "提示：注意变量类型与循环终止条件。",
    ],
    "short_answer": [
        "先列出题目考查的核心概念有哪些。",
        "用自己的话复述这个概念的定义，再组织答案。",
        "提示：从定义、特点、应用三个方面组织。",
    ],
}


def get_exercises(kp_id: int, count: int = 2) -> List[Dict]:
    """
    获取某知识点的配套练习题。

    Returns:
        [{id, type, stem, answer, analysis, kp_id, difficulty}]
    """
    # 优先 exam_bank（使用原始 EXAM_QUESTIONS，含答案/解析）
    bank = [q for q in EXAM_QUESTIONS if q.get("kp_id") == kp_id]
    if bank:
        return bank[:count]

    # 兜底：预置讲稿中的例题
    preset = get_preset_script(kp_id)
    if preset and preset.get("example"):
        ex = preset["example"]
        return [{
            "id": f"preset_{kp_id}",
            "type": "short_answer",
            "stem": ex["stem"],
            "answer": ex["answer"],
            "analysis": ex["analysis"],
            "kp_id": kp_id,
            "difficulty": "入门",
        }]

    # 最终兜底：通用题
    name = preset["name"] if preset else f"知识点{kp_id}"
    return [{
        "id": f"generic_{kp_id}",
        "type": "short_answer",
        "stem": f"请简述 {name} 的基本概念与使用要点。",
        "answer": "（开放题，言之有理即可）",
        "analysis": f"考查对 {name} 的理解，建议从定义、语法、应用场景作答。",
        "kp_id": kp_id,
        "difficulty": "入门",
    }]


def check_answer(exercise: Dict, student_input: str) -> Dict[str, Any]:
    """
    判定练习作答，返回对错与分层引导。

    Returns:
        {
            "correct": 1 | 0 | None,
            "feedback_steps": [str],   # 答错时的引导步骤，最后是完整解析
            "score": float | None,
            "pending": bool,
        }
    """
    qtype = exercise.get("type", "unknown")
    answer = exercise.get("reference_answer") or exercise.get("answer", "")

    correct = None
    score = None
    pending = True

    # 客观题走确定性规则
    normalized_type = "single_choice" if qtype == "choice" else qtype
    if normalized_type in OBJECTIVE_TYPES:
        try:
            result: GradeResult = grade_objective({**exercise, "type": normalized_type}, student_input)
            pending = result.needs_review or result.correct is None
            correct = None if pending else result.correct
            score = None if pending else result.score
        except Exception:
            # 判分不可用不能猜测对错，也不能用字符串相等代替语义评分。
            pending = True

    feedback_steps: List[str] = []
    if correct == 1:
        feedback_steps.append("回答正确！")
        if exercise.get("analysis"):
            feedback_steps.append(f"巩固：{exercise['analysis']}")
    else:
        if pending:
            feedback_steps.append("本次作答待评价，尚未判定对错，不计入知识点掌握度。")
        templates = _GUIDANCE_TEMPLATES.get(qtype, _GUIDANCE_TEMPLATES["short_answer"])
        feedback_steps.extend(templates)
        if exercise.get("analysis"):
            feedback_steps.append(f"完整解析：{exercise['analysis']}")
        if answer and not str(exercise.get("id", "")).startswith("generic_"):
            feedback_steps.append(f"参考答案：{answer}")

    return {"correct": correct, "feedback_steps": feedback_steps, "score": score,
            "pending": pending, "needs_review": pending}
