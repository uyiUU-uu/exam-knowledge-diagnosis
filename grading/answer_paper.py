"""Transcribe a completed paper in one pass; never solve during recognition."""
import math
import re

from grading.paper_annotations import valid_bbox

QUESTION_TYPES = {"single_choice", "multi_choice", "judge", "fill", "programming", "short_answer"}
_INCOMPLETE_WARNING = re.compile(
    r"跨页|缺页|不完整|条件不足|续页|续答|cross[ -]?page|incomplete|missing (?:page|context|condition)",
    re.IGNORECASE,
)


def _text(value, limit):
    return value[:limit] if isinstance(value, str) else ""


def _warnings(value):
    return [_text(v, 500) for v in value[:10] if isinstance(v, str)] if isinstance(value, list) else []


def incomplete_check(question):
    """Missing paper content cannot become a definitive answer verdict."""
    if not question.get("incomplete") or question.get("content_complete") is True:
        return None
    return {
        "verdict": "uncertain",
        "reason": "本题可能跨页或缺少条件，请先补齐完整题目与作答，并确认内容已补齐；当前不能可靠判断对错。",
        "correction": "请对照原卷及续页，补齐完整题干、题目要求和学生实际作答后再检查。",
        "reference_origin": "missing",
    }


def recognize_answer_page(png, page_id, start_index=0):
    from grading.scan_engine import _vision_json
    data, error = _vision_json([png],
        "转录一张已经完成作答的C语言试卷，本次同时识别题目与学生实际作答，不解题、不批改、不补全代码。"
        "区分印刷题干、选项、题目自身要求与学生填写内容；不得把学生答案当作参考答案。"
        "reference_answer仅当页面明确印有参考答案或答案表时转录，否则必须为空，不得推导。"
        "每道题单独记录；跨页题或缺少题干、条件、续页作答时，保留本页可见部分，"
        "incomplete必须为true并用warnings说明缺失内容，不猜测缺页内容；完整题目用false。"
        "无法辨认的字符使用[?]并降低confidence；空白作答保持空字符串。"
        "bbox必须框住该题的题干、要求和学生作答，避免相邻题；坐标为0到1的[左,上,右,下]，"
        "无法确定位置用null，不可虚构框。type只能为single_choice/multi_choice/judge/fill/programming/short_answer。"
        '输出JSON：{"questions":[{"label":"1","type":"fill","stem":"原题及要求",'
        '"options":{},"student_answer":"实际作答","reference_answer":"",'
        '"bbox":null,"confidence":0.0,"incomplete":false,"warnings":[]}],"warnings":[]}。')
    if data is None:
        raise ValueError(error or "试卷识别失败，请检查模型配置后重试")
    rows = data.get("questions")
    if not isinstance(rows, list) or len(rows) > 80:
        raise ValueError("识别结果的题目格式无效或超过80题，请拆分上传")
    questions = []
    page_warnings = _warnings(data.get("warnings"))
    for row in rows:
        if not isinstance(row, dict):
            continue
        stem = _text(row.get("stem"), 16000).strip()
        if not stem:
            continue
        options = row.get("options") or {}
        options = {str(k).upper(): _text(v, 4000) for k, v in options.items()
                   if isinstance(k, str) and k.upper() in "ABCDEFGH" and len(k) == 1
                   and isinstance(v, str)} if isinstance(options, dict) else {}
        typ = row.get("type")
        if typ == "choice":
            typ = "single_choice"
        if typ not in QUESTION_TYPES:
            typ = "short_answer"
        confidence = row.get("confidence", 0)
        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not math.isfinite(confidence):
            confidence = 0
        box = valid_bbox(row.get("bbox"))
        warnings = _warnings(row.get("warnings"))
        incomplete = row.get("incomplete") is True or any(
            _INCOMPLETE_WARNING.search(warning) for warning in warnings + page_warnings)
        if box is None:
            warnings.append("未可靠定位，请在原卷上调整本题区域")
        reference = _text(row.get("reference_answer"), 30000)
        questions.append({"id": f"q{start_index + len(questions) + 1:03d}",
            "label": _text(row.get("label"), 100) or str(start_index + len(questions) + 1),
            "type": typ, "stem": stem, "options": options,
            "student_answer": _text(row.get("student_answer"), 30000),
            "reference_answer": reference, "reference_source": "visible_on_paper" if reference else "missing",
            "page_id": page_id, "bbox": box, "confidence": max(0, min(.95, confidence)),
            "warnings": warnings, "incomplete": incomplete, "content_complete": False})
    return {"questions": questions, "warnings": page_warnings}


def checking_client():
    """Reuse connection settings only, with a separate grading-purpose client."""
    from grading.llm_client import LLMClient, LLMConfig
    configured = LLMClient.from_env()
    if configured.is_available():
        return configured
    from tutor.runtime import settings
    config = settings()
    return LLMClient(LLMConfig(api_key=config["TUTOR_LLM_API_KEY"],
        base_url=config["TUTOR_LLM_BASE_URL"], model=config["TUTOR_LLM_MODEL"], purpose="grading"))
