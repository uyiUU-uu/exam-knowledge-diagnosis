"""
客观题批改引擎（方案阶段二，目标：已自动判定的题 100% 正确）
================================
题型覆盖：单选、多选、判断、填空。

达成 100% 的核心策略（与方案一致）：
1. 确定性优先 —— 所有比对均为精确规则，不做模糊匹配。
2. 规范化 —— 比对前对学生答案与标准答案做统一规范化
   （自然文字压缩空白、数值统一进制、多选排序），消除表示形式差异。
   C 代码保留标识符大小写与字符串内容，只忽略词元之间的空白。
3. 等价答案集 —— 填空题标准答案可能有多等价形式（如 88 / 0x58 / 0130），
   命中等价集中任一项即判对。
4. 低置信度降级人工 —— 凡无法唯一确定对错的作答（空白、无法解析、
   歧义），不猜测，直接标记 needs_review 转入人工复核，且不计入
   「自动判定」集合。由此保证「凡自动判定的题，结果 100% 正确」。

判分结果带审计字段（expected/given/confidence/detail），可逐条回溯。
"""

from dataclasses import dataclass, field
from typing import List, Optional, Dict, Any
import re
import math

# 题型常量
Q_SINGLE_CHOICE = "single_choice"
Q_MULTI_CHOICE = "multi_choice"
Q_JUDGE = "judge"
Q_FILL = "fill"

OBJECTIVE_TYPES = {Q_SINGLE_CHOICE, Q_MULTI_CHOICE, Q_JUDGE, Q_FILL}

# 数值比较默认容差
DEFAULT_TOLERANCE = 1e-6


@dataclass
class GradeResult:
    """单题判分结果（含审计信息）"""
    question_id: str
    qtype: str
    correct: Optional[int]      # 1=对, 0=错, None=待人工
    score: float                # 得分
    max_score: float            # 满分
    confidence: float           # 判定置信度 0~1
    needs_review: bool          # 是否需人工复核
    expected: Any = None        # 标准答案
    given: Any = None           # 学生答案（原始）
    detail: str = ""            # 判定说明

    @property
    def is_objective(self) -> bool:
        return self.qtype in OBJECTIVE_TYPES


# ==================== 规范化 ====================

def _norm_text(s: Any) -> str:
    """基础文本规范化：转字符串、去首尾空白、压缩内部空白"""
    if s is None:
        return ""
    return re.sub(r"\s+", " ", str(s)).strip()


def _norm_choice_single(s: Any) -> str:
    """只接受一个明确的选项；多选标记、涂改和解释文字交由复核。"""
    t = _to_full_width(_norm_text(s)).upper()
    m = re.fullmatch(r"(?:答案|选项|选择|选)?\s*(?:是|为)?\s*[:：]?\s*[\(\[【]?\s*([A-Z])\s*[\)\]】.。]?", t)
    return m.group(1) if m else ""


def _norm_choice_multi(s: Any) -> str:
    """多选规范化：统一全半角后提取所有合法选项字母、去重、排序（消除顺序/分隔符差异）"""
    t = _to_full_width(_norm_text(s)).upper()
    letters = sorted(set(re.findall(r"[A-Z]", t)))
    return "".join(letters)


_TF_TRUE = {"T", "TRUE", "对", "正确", "√", "YES", "Y", "1"}
_TF_FALSE = {"F", "FALSE", "错", "错误", "×", "X", "NO", "N", "0"}


def _norm_tf(s: Any) -> Optional[bool]:
    """判断题规范化：统一全半角后映射到 True/False；无法识别返回 None（降级人工）"""
    t = _to_full_width(_norm_text(s)).upper()
    if t in _TF_TRUE:
        return True
    if t in _TF_FALSE:
        return False
    return None


def _to_full_width(s: str) -> str:
    """全角转半角（数字/字母），消除输入法全半角差异"""
    out = []
    for ch in s:
        code = ord(ch)
        if 0xFF01 <= code <= 0xFF5E:
            out.append(chr(code - 0xFEE0))
        else:
            out.append(ch)
    return "".join(out)


def _parse_number(s: Any) -> Optional[float]:
    """把作答解析为数值：支持十进制、0x 十六进制、0 前缀八进制、浮点、科学计数。"""
    t = _to_full_width(_norm_text(s)).strip()
    if not t:
        return None
    t = t.rstrip(".") if t.endswith(".") and t.count(".") == 1 and len(t) > 1 else t
    try:
        tl = t.lower()
        if tl.startswith("0x") or tl.startswith("-0x"):
            return float(int(t, 16))
        # 0 开头的多位整数按八进制（如 0130），但 "0" / "0.x" 除外
        if re.fullmatch(r"-?0[0-7]+", t):
            return float(int(t, 8))
        value = float(t)
        return value if math.isfinite(value) else None
    except (ValueError, OverflowError):
        return None


_C_TOKENS = re.compile(
    r'''(?:[LuU]|u8)?"(?:\\.|[^"\\])*"|(?:[LuU])?'(?:\\.|[^'\\])*'|'''
    r"[A-Za-z_][A-Za-z_0-9]*|(?:\d+(?:\.\d*)?|\.\d+)(?:[eEpP][+-]?\d+)?|"
    r"<<=|>>=|\+\+|--|->|&&|\|\||<=|>=|==|!=|\+=|-=|\*=|/=|%=|<<|>>|&=|\|=|\^=|\S"
)


def _fill_format(question: Dict, expected: Any) -> str:
    """优先采用题库声明；未声明时对 C 标识符/表达式做保守比对。"""
    declared = question.get("answer_format")
    if declared in ("text", "code", "output"):
        return declared
    text = str(expected or "").strip()
    if _parse_number(text) is not None:
        return "number"
    if re.search(r"(?:运行|执行|程序).{0,20}输出|输出(?:结果|内容|为|是)", str(question.get("stem", ""))):
        return "output"
    if re.search(r'''["'()\[\]{};:+*/%=<>!&|^~?\-]''', text):
        return "code"
    words = re.findall(r"[A-Za-z_][A-Za-z_0-9]*", text)
    # 本系统题库为 C 语言；未声明的拉丁词可能是标识符，不能擅自忽略大小写。
    # 自然英文可由题库明确标注 answer_format=text。
    if words:
        return "code"
    return "text"


def _norm_fill_token(s: Any, case_sensitive: bool = False, answer_format: str = "text"):
    if answer_format == "code":
        # 不压缩字符串内空格，也不合并 float double、+ + 等不同词元。
        return tuple(_C_TOKENS.findall(str(s if s is not None else "").strip()))
    if answer_format == "output":
        return str(s if s is not None else "").strip()
    text = _to_full_width(_norm_text(s))
    return text if case_sensitive else text.casefold()


# ==================== 判分 ====================

def grade_choice(question: Dict, answer: Any, max_score: float = 1.0) -> GradeResult:
    """单选/多选判分（集合相等 / 精确匹配）"""
    qid = str(question.get("id", ""))
    qtype = question.get("type", Q_SINGLE_CHOICE)
    expected = question.get("answer", "")

    if qtype == Q_MULTI_CHOICE:
        exp = _norm_choice_multi(expected)
        giv = _norm_choice_multi(answer)
    else:
        exp = _norm_choice_single(expected)
        giv = _norm_choice_single(answer)

    res = GradeResult(qid, qtype, None, 0.0, max_score, 1.0, False,
                      expected=expected, given=answer)

    # 题库答案缺失/无法解析时必须转人工：否则 exp 为空串会让全体学生被判错且 confidence=1.0
    if not exp:
        res.needs_review = True
        res.confidence = 0.0
        res.correct = None
        res.detail = "题库标准答案缺失或无法解析"
        return res

    if not giv:
        res.needs_review = True
        res.confidence = 0.0
        res.detail = "未作答或无法识别选项"
        return res

    res.correct = 1 if giv == exp else 0
    res.score = max_score if res.correct == 1 else 0.0
    res.detail = f"标准答案 {exp}，作答 {giv}"
    return res


def grade_judge(question: Dict, answer: Any, max_score: float = 1.0) -> GradeResult:
    """判断题判分"""
    qid = str(question.get("id", ""))
    expected = _norm_tf(question.get("answer", ""))
    given = _norm_tf(answer)

    res = GradeResult(qid, Q_JUDGE, None, 0.0, max_score, 1.0, False,
                      expected=question.get("answer", ""), given=answer)

    if expected is None:
        # 题库答案本身异常 -> 标记，需人工/维护题库
        res.needs_review = True
        res.confidence = 0.0
        res.detail = "题库标准答案无法解析"
        return res
    if given is None:
        res.needs_review = True
        res.confidence = 0.0
        res.detail = "无法识别作答（非判断形式）"
        return res

    res.correct = 1 if given == expected else 0
    res.score = max_score if res.correct == 1 else 0.0
    res.detail = f"标准 {'对' if expected else '错'}，作答 {'对' if given else '错'}"
    return res


def grade_fill(question: Dict, answer: Any, max_score: float = 1.0,
               tolerance: float = DEFAULT_TOLERANCE,
               case_sensitive: Optional[bool] = None) -> GradeResult:
    """填空题判分：数值等价、显式等价答案及保留 C 语义的比对。"""
    qid = str(question.get("id", ""))
    expected = question.get("answer", "")
    equivalents = question.get("equivalents") or []
    candidates = [expected] + list(equivalents)
    answer_format = _fill_format(question, expected)
    if case_sensitive is None:
        case_sensitive = bool(question.get("case_sensitive", False))

    res = GradeResult(qid, Q_FILL, None, 0.0, max_score, 1.0, False,
                      expected=expected, given=answer)

    if not any(_norm_text(candidate) for candidate in candidates):
        res.needs_review = True
        res.confidence = 0.0
        res.detail = "题库标准答案缺失"
        return res

    if _norm_text(answer) == "":
        res.needs_review = True
        res.confidence = 0.0
        res.detail = "未作答"
        return res

    # 1) 数值通道：学生与所有候选答案都可解析为数值时，按容差比较
    giv_num = _parse_number(answer) if answer_format in ("number", "text") else None
    if giv_num is not None:
        for cand in candidates:
            cnum = _parse_number(cand)
            if cnum is not None and abs(giv_num - cnum) <= tolerance:
                res.correct = 1
                res.score = max_score
                res.detail = f"数值等价：作答 {answer} ≈ 标准 {cand}"
                return res
        # 学生是数值但均不匹配 -> 明确判错（确定性）
        res.correct = 0
        res.detail = f"数值不匹配：作答 {answer}，标准 {expected}"
        return res

    # 2) 文本通道：规范化后与等价集比对
    giv_txt = _norm_fill_token(answer, case_sensitive, answer_format)
    if not giv_txt:
        res.needs_review = True
        res.confidence = 0.0
        res.detail = "作答无法解析"
        return res
    for cand in candidates:
        if _norm_fill_token(cand, case_sensitive, answer_format) == giv_txt:
            res.correct = 1
            res.score = max_score
            res.detail = f"命中等价答案：{cand}"
            return res

    res.correct = 0
    res.detail = f"文本不匹配：作答 {answer}，标准 {expected}"
    return res


def grade_objective(question: Dict, answer: Any, max_score: float = 1.0) -> GradeResult:
    """客观题统一入口：按题型分发"""
    qtype = question.get("type", "")
    if qtype in (Q_SINGLE_CHOICE, Q_MULTI_CHOICE):
        return grade_choice(question, answer, max_score)
    if qtype == Q_JUDGE:
        return grade_judge(question, answer, max_score)
    if qtype == Q_FILL:
        return grade_fill(question, answer, max_score)
    raise ValueError(f"非客观题题型: {qtype}")


def summarize(results: List[GradeResult]) -> Dict:
    """判分汇总：区分「已自动判定」与「待人工」"""
    auto = [r for r in results if not r.needs_review and r.correct is not None]
    review = [r for r in results if r.needs_review]
    correct_cnt = sum(1 for r in auto if r.correct == 1)
    return {
        "total": len(results),
        "auto_graded": len(auto),
        "needs_review": len(review),
        "correct": correct_cnt,
        "wrong": len(auto) - correct_cnt,
        # 自动判定的题中，答对率（不是判分正确率；判分本身要求 100%）
        "auto_accuracy": (correct_cnt / len(auto)) if auto else 0.0,
        "score": sum(r.score for r in results),
        "max_score": sum(r.max_score for r in results),
    }
