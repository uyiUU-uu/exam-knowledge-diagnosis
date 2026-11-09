"""
单卷作答质量筛查层（方案「异常与空白作答处理」在现有技术栈下的最小落地）
================================
在判分之前给一份作答做「卷面体检」，把脏数据挡在诊断之外（简单规则，零外部依赖）：

- 整卷空白 / 空白率过高        -> 拒绝自动判分，不入库
- 单题空白                     -> 单列，交由判分层 needs_review 处理
- 无意义作答（不会/略/见上…）  -> 视为未作答，不作为掌握度证据
- 作答长度极端（过短 / 过长）  -> 标记
- 题号缺失（题库中不存在）     -> 标记

verdict 三档：
    pass    正常，可自动判分
    review  需人工复核（空白率偏高 / 无意义作答较多 / 存在异常）
    reject  整卷几乎空白，拒绝自动判分

对外接口：
- screen_items(items) -> Dict    items: [{question_id, qtype, answer, found?}]
"""

from typing import List, Dict, Any
import re

# 空白率阈值
BLANK_REJECT_RATIO = 0.9     # >= 90% 空白 -> 拒绝
BLANK_REVIEW_RATIO = 0.5     # >= 50% 空白 -> 转人工
NONANSWER_REVIEW_MIN = 3     # 无意义作答 >= 3 题 -> 转人工

# 长度极端阈值
MIN_LEN = 1
MAX_LEN = 8000

# 无意义作答词典（规范化为无标点、小写后比对）
NON_ANSWER_TOKENS = {
    "不会", "不知道", "不清楚", "忘了", "略", "无", "没有", "见上", "同上",
    "不会做", "没学", "空", "-", "—", "n/a", "na", "不知道啊", "不懂",
}
# 极短且含以下关键词也视为无意义
_NONANSWER_HINTS = ("不会", "不知道", "不清楚", "忘了", "没学")


def _norm(ans: Any) -> str:
    """规范化：去空白与常见标点，转小写"""
    if not isinstance(ans, str):
        return ""
    return re.sub(r"[\s。，,\.!！?？、;；:：]+", "", ans).lower()


def _is_blank(ans: Any) -> bool:
    return ans is None or (isinstance(ans, str) and ans.strip() == "")


def _is_nonanswer(ans: Any) -> bool:
    """无意义作答：空白之外，语义上等于没作答"""
    t = _norm(ans)
    if not t:
        return False
    if t in NON_ANSWER_TOKENS:
        return True
    if len(t) <= 8 and any(k in t for k in _NONANSWER_HINTS):
        return True
    return False


def screen_items(items: List[Dict]) -> Dict:
    """
    对一份作答的题项做卷面体检。items 元素可含 found=False 表示题号不存在。
    返回结构化筛查结论（不改动作答本身）。
    """
    items = items or []
    total = len(items)
    blank_ids: List[str] = []
    nonanswer_ids: List[str] = []
    missing_ids: List[str] = []
    too_short_ids: List[str] = []
    too_long_ids: List[str] = []

    for it in items:
        qid = str(it.get("question_id", ""))
        ans = it.get("answer")
        if it.get("found") is False:
            missing_ids.append(qid)
            continue
        if _is_blank(ans):
            blank_ids.append(qid)
            continue
        if _is_nonanswer(ans):
            nonanswer_ids.append(qid)
            continue
        if isinstance(ans, str):
            n = len(ans.strip())
            if n < MIN_LEN:
                too_short_ids.append(qid)
            elif n > MAX_LEN:
                too_long_ids.append(qid)

    unusable = len(blank_ids) + len(nonanswer_ids)
    effective = total - unusable
    blank_ratio = (unusable / total) if total else 1.0

    if total == 0:
        verdict, action = "review", "manual_review"
    elif blank_ratio >= BLANK_REJECT_RATIO:
        verdict, action = "reject", "reject"
    elif (blank_ratio >= BLANK_REVIEW_RATIO
          or len(nonanswer_ids) >= NONANSWER_REVIEW_MIN
          or len(too_long_ids) > 0
          or (total > 0 and len(missing_ids) / total >= 0.5)):
        verdict, action = "review", "manual_review"
    else:
        verdict, action = "pass", "accept"

    return {
        "total": total,
        "effective": effective,                 # 有效作答题数
        "blank_count": len(blank_ids),
        "nonanswer_count": len(nonanswer_ids),
        "missing_count": len(missing_ids),
        "abnormal_len_count": len(too_short_ids) + len(too_long_ids),
        "blank_ratio": round(blank_ratio, 4),
        "verdict": verdict,
        "recommended_action": action,
        "flags": {
            "blank_ids": blank_ids,
            "nonanswer_ids": nonanswer_ids,
            "missing_ids": missing_ids,
            "too_short_ids": too_short_ids,
            "too_long_ids": too_long_ids,
        },
    }
