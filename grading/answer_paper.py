"""个人试卷核对辅助：只做完整性校验，不判分、不推导答案。"""


def incomplete_check(question):
    """题干或作答不完整时，不能给出确定性的对错结论。"""
    if not question.get("incomplete") or question.get("content_complete") is True:
        return None
    return {
        "verdict": "uncertain",
        "reason": "本题可能跨页或缺少条件，请先补齐完整题目与作答，并确认内容已补齐；当前不能可靠判断对错。",
        "correction": "请对照原卷及续页，补齐完整题干、题目要求和学生实际作答后再检查。",
        "reference_origin": "missing",
    }
