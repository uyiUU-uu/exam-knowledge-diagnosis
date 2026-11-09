"""
题目质量体检（两级模式）
================================
对拍照识别或手动输入的题目进行质量检查，输出 {level, issues[], question_type}。

两级模式：
- 规则模式（始终可用）：完整性、必填字段、条件缺失（数值/变量）、题型归类
- LLM 模式（需 LLMClient）：在规则模式基础上增加歧义检测（多解/表述不清）

level: "good" | "warning" | "error"
"""
import re
from typing import List, Dict, Optional, Any

# 题型判定关键词
_JUDGE_PATTERNS = [r'判断', r'对错', r'是否正确', r'正确的打', r'错误的打']
_CHOICE_PATTERNS = [r'[A-DＡ-Ｄ][\.．、]', r'选项', r'选择']
_PROGRAMMING_PATTERNS = [r'编写程序', r'写一个函数', r'实现', r'代码', r'程序', r'\bint\s+main', r'#include']
_FILL_PATTERNS = [r'填空', r'____+', r'＿＿']
_SHORT_ANSWER_PATTERNS = [r'简述', r'说明', r'解释', r'为什么', r'如何', r'分析']

QUESTION_TYPES = ("judge", "choice", "fill", "programming", "short_answer", "unknown")


def classify_question(text: str, options: Optional[List[str]] = None) -> str:
    """规则化题型归类。返回 QUESTION_TYPES 之一。"""
    if not text:
        return "unknown"
    if options and len(options) >= 2:
        return "choice"
    for pat in _PROGRAMMING_PATTERNS:
        if re.search(pat, text):
            return "programming"
    for pat in _JUDGE_PATTERNS:
        if re.search(pat, text):
            return "judge"
    for pat in _FILL_PATTERNS:
        if re.search(pat, text):
            return "fill"
    for pat in _SHORT_ANSWER_PATTERNS:
        if re.search(pat, text):
            return "short_answer"
    # 兜底：含 A/B/C/D 选项标记视为选择
    if re.search(r'[A-DＡ-Ｄ][\.．、\)]', text):
        return "choice"
    return "unknown"


def _rule_check(text: str, options: Optional[List[str]]) -> Dict[str, Any]:
    """规则化体检：完整性 + 条件缺失 + 题型。返回 {level, issues[]}"""
    issues: List[str] = []
    stripped = (text or "").strip()

    # 1. 完整性
    if not stripped:
        issues.append("题目内容为空")
    elif len(stripped) < 4:
        issues.append("题目内容过短，可能识别不完整")

    # 2. 选择题必须有选项
    qtype = classify_question(stripped, options)
    if qtype == "choice" and not (options and len(options) >= 2):
        issues.append("选择题缺少选项（A/B/C/D）")

    # 3. 填空题应有填空标记
    if qtype == "fill" and not re.search(r'____+|＿＿', stripped):
        issues.append("填空题缺少填空标记")

    # 4. 计算题条件缺失检测（含数值运算关键词但无数字）
    calc_keywords = [r'等于', r'结果', r'值为', r'输出', r'计算', r'表达式']
    if any(re.search(k, stripped) for k in calc_keywords):
        if not re.search(r'\d', stripped):
            issues.append("疑似计算题但未检测到数字，可能缺少已知条件")

    # 5. 编程题应包含要求说明
    if qtype == "programming" and len(stripped) < 10:
        issues.append("编程题描述过于简短，功能要求不明确")

    # 等级判定
    if any("空" in i or "缺少" in i for i in issues):
        level = "error"
    elif issues:
        level = "warning"
    else:
        level = "good"
    return {"level": level, "issues": issues}


def _llm_ambiguity_check(text: str, llm_client) -> List[str]:
    """LLM 歧义检测。失败返回空列表（不阻塞流程）。"""
    if llm_client is None or not getattr(llm_client, "is_available", lambda: False)():
        return []
    system = ("你是严谨的 C 语言命题专家。请检查下面这道题是否存在歧义、多解、"
              "条件缺失或表述不清。只列出确实存在的问题，没有问题就输出空 JSON。"
              "只输出 JSON，不要输出多余内容。")
    user = f"【题目】\n{text}\n\n请输出 JSON：{{\"ambiguities\": [\"问题1\", \"问题2\", ...]}}"
    raw = llm_client._chat(system, user) if hasattr(llm_client, "_chat") else None
    if not raw:
        return []
    m = re.search(r"\{.*\}", raw, flags=re.S)
    if not m:
        return []
    try:
        import json
        data = json.loads(m.group(0))
        return [str(x) for x in data.get("ambiguities", []) if str(x).strip()]
    except Exception:
        return []


def check_question(text: str, options: Optional[List[str]] = None,
                   llm_client=None) -> Dict[str, Any]:
    """
    题目质量体检统一入口。

    Args:
        text: 题目文本
        options: 选项列表（选择题）
        llm_client: LLMClient 实例（可选，提供则启用歧义检测）

    Returns:
        {
            "level": "good" | "warning" | "error",
            "issues": [str],
            "question_type": str,
            "ambiguity_checked": bool  # 是否进行了 LLM 歧义检测
        }
    """
    rule = _rule_check(text, options)
    qtype = classify_question(text, options)

    ambiguity_issues = _llm_ambiguity_check(text, llm_client)
    ambiguity_checked = bool(ambiguity_issues) or (llm_client is not None and
                                                    getattr(llm_client, "is_available", lambda: False)())

    all_issues = rule["issues"] + [f"[歧义] {a}" for a in ambiguity_issues]

    # LLM 发现歧义则至少 warning
    level = rule["level"]
    if ambiguity_issues and level == "good":
        level = "warning"
    if ambiguity_issues and any("多解" in a or "条件缺失" in a for a in ambiguity_issues):
        level = "error"

    return {
        "level": level,
        "issues": all_issues,
        "question_type": qtype,
        "ambiguity_checked": ambiguity_checked,
    }
