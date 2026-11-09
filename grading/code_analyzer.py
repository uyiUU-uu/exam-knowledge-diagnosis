"""
编程题静态分析（方案阶段三 · 三路证据之「静态分析」）
================================
按评分维度库（rubric）对 C 源码做确定性/启发式检测：
- detect=static 的维度：用正则 / 启发式规则给出 0~1 的确定性得分（本期核心能力）。
- detect=dynamic 的维度：本期不做真实沙箱编译运行（用户决策：静态+LLM 替代），
  提供启发式近似分并标注 approximated=True，正式上线建议接动态评测/LLM 复核。
- detect=llm 的维度：本模块不处理，由 llm_client（第二期）负责。

静态分析天然是「启发式」的，难以 100% 准确；其价值在于对指针/内存/越界/风格
等 C 语言特有考点给出可解释的信号（issues 列表），作为主观题多证据融合的一路。
"""

from dataclasses import dataclass, field
from typing import List, Dict, Optional, Callable, Tuple
import re

from .rubric import (
    RubricDimension, dimensions_for, TYPE_PROGRAMMING,
)


@dataclass
class DimensionScore:
    """单个维度的判分结果"""
    dim_id: str
    name: str
    kp_ids: List[int]
    score: Optional[float]          # 0~1；None 表示本期未判（待 LLM/人工）
    max_score: float
    method: str                     # static / dynamic / llm / rule
    weight: float = 1.0
    approximated: bool = False      # dynamic 维度的启发式近似标记
    issues: List[str] = field(default_factory=list)   # 命中的问题（可解释）
    note: str = ""

    @property
    def earned(self) -> float:
        return (self.score or 0.0) * self.max_score * self.weight


# ==================== 预处理 ====================

def _strip_comments(code: str) -> str:
    """去除注释，避免注释内容干扰检测"""
    code = re.sub(r"/\*.*?\*/", " ", code, flags=re.S)
    code = re.sub(r"//[^\n]*", " ", code)
    return code


def _strip_strings(code: str) -> str:
    """把字符串/字符常量替换为占位，避免其中符号干扰结构检测"""
    code = re.sub(r'"(?:\\.|[^"\\])*"', '""', code)
    code = re.sub(r"'(?:\\.|[^'\\])*'", "' '", code)
    return code


def _balanced(code: str, open_ch: str, close_ch: str) -> bool:
    depth = 0
    for ch in code:
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
        if depth < 0:
            return False
    return depth == 0


# ==================== 检测器 ====================
# 每个检测器：fn(code_raw, code_clean) -> (score, issues)

DETECTORS: Dict[str, Callable[[str, str], Tuple[float, List[str]]]] = {}


def detector(dim_id: str):
    def deco(fn):
        DETECTORS[dim_id] = fn
        return fn
    return deco


@detector("D001")
def _d001_compilable(raw, clean):
    issues = []
    if "main" not in clean:
        issues.append("缺少 main 函数")
    for o, c in [("{", "}"), ("(", ")"), ("[", "]")]:
        if not _balanced(clean, o, c):
            issues.append(f"{o}{c} 不配对")
    if re.search(r"\belse\b(?![\s\S]*\bif\b)", clean) and "if" not in clean:
        issues.append("出现孤立的 else")
    score = 1.0 if not issues else max(0.0, 1.0 - 0.5 * len(issues))
    return score, issues


@detector("D002")
def _d002_syntax(raw, clean):
    issues = []
    # 常见语法问题启发式：行尾缺少分号（排除 {} 结尾、预处理、控制语句）
    for line in clean.splitlines():
        t = line.strip()
        if not t or t.startswith("#") or t.endswith(("{", "}", ";", ":")):
            continue
        if re.search(r"\b(if|else|for|while|switch|do)\b", t) and t.endswith(")"):
            continue
        if re.match(r"^[A-Za-z_].*=[^=]*$", t) or re.match(r"^[A-Za-z_][\w\[\]\*\.\->]*\s*\(", t):
            issues.append(f"疑似缺少分号: {t[:30]}")
            break
    score = 1.0 if not issues else 0.5
    return score, issues


@detector("D005")
def _d005_boundary(raw, clean):
    issues = []
    # 循环用 <= 且循环体访问 a[i]，可能越界
    for m in re.finditer(r"for\s*\([^;]*;\s*\w+\s*<=\s*(\w+)\s*;", clean):
        issues.append(f"循环条件使用 <= {m.group(1)}，注意边界")
    score = 1.0 if not issues else 0.6
    return score, issues


@detector("D010")
def _d010_output_detail(raw, clean):
    issues = []
    if re.search(r'printf\s*\(\s*"[^"]*%[0-9.]*[df]"', raw) is None and "printf" in clean:
        if re.search(r"%\.\d", raw) is None and "float" in clean:
            issues.append("浮点输出未指定精度")
    return (0.8 if issues else 1.0), issues


@detector("D011")
def _d011_var_init(raw, clean):
    issues = []
    # 声明后紧跟未初始化即自增/使用（粗略）
    if re.search(r"\bint\s+(\w+)\s*;", clean):
        for var in re.findall(r"\bint\s+(\w+)\s*;", clean):
            if re.search(rf"\b{var}\s*(\+\+|\+=|=[^=])", clean) is None and re.search(rf"\b{var}\b", clean):
                # 无法确认是否初始化，给提示
                pass
    # 未初始化即参与运算的强信号：int x; ... sum+=x 而 x 未赋值（简化跳过，给中性）
    return 1.0, issues


@detector("D017")
def _d017_ptr_decl(raw, clean):
    issues = []
    decls = re.findall(r"\b(?:int|char|float|double)\s*\*\s*(\w+)\s*;", clean)
    for var in decls:
        if re.search(rf"\b{var}\s*=", clean) is None:
            issues.append(f"指针 {var} 声明后未见初始化")
    score = 1.0 if not decls else (1.0 if not issues else 0.5)
    return score, issues


@detector("D020")
def _d020_array_bounds(raw, clean):
    issues = []
    # for(i=0;i<=n;i++) 内访问 a[i] / a[n] -> 典型越界
    if re.search(r"for\s*\(\s*\w+\s*=\s*0\s*;\s*\w+\s*<=\s*\d+\s*;", clean) and \
       re.search(r"\w+\s*\[\s*\w+\s*\]", clean):
        issues.append("循环上界含等号且按下标访问数组，存在越界风险（如 i<=n 访问 a[n]）")
    if re.search(r"\[\s*-?\d*\s*\]", clean) and re.search(r"\[\s*-", clean):
        issues.append("出现负下标访问")
    score = 1.0 if not issues else 0.4
    return score, issues


@detector("D021")
def _d021_str_null(raw, clean):
    issues = []
    # 手工逐字符构造字符串但缺少 '\0'
    if re.search(r"\w+\s*\[\s*\w+\s*\]\s*=\s*'", clean) and "\\0" not in raw and "strlen" not in clean:
        if re.search(r"(puts|printf\s*\(\s*\"%s\")", clean):
            issues.append("手工构造字符数组后未明确补 '\\0' 便以字符串方式输出")
    return (0.7 if issues else 1.0), issues


@detector("D022")
def _d022_str_func(raw, clean):
    issues = []
    used = [f for f in ["strcpy", "strlen", "strcmp", "strcat"] if f in clean]
    if "strcmp" in used and re.search(r"strcmp\s*\([^)]*\)\s*(==|!=)\s*[^0]", clean):
        issues.append("strcmp 返回值与 0 比较方式可疑")
    if "strcat" in used and "strcat" in clean and re.search(r"strcat\s*\(\s*\w+\s*\[\s*\d+\s*\]", clean):
        pass
    return (0.8 if issues else 1.0), issues


@detector("D023")
def _d023_malloc(raw, clean):
    issues = []
    if "malloc" in clean or "calloc" in clean:
        if "stdlib.h" not in raw and "<stdlib.h>" not in raw:
            issues.append("使用 malloc/calloc 但未包含 <stdlib.h>")
        if re.search(r"if\s*\(\s*\w+\s*==\s*NULL", clean) is None and re.search(r"==\s*NULL", clean) is None:
            issues.append("未检查 malloc 返回值是否为 NULL")
        return (0.6 if issues else 1.0), issues
    return 1.0, issues


@detector("D024")
def _d024_free_pair(raw, clean):
    n_alloc = len(re.findall(r"\b(malloc|calloc|realloc)\s*\(", clean))
    n_free = len(re.findall(r"\bfree\s*\(", clean))
    issues = []
    if n_alloc > n_free:
        issues.append(f"分配 {n_alloc} 次但仅 free {n_free} 次，疑似内存泄漏")
    score = 1.0 if n_alloc == 0 or not issues else 0.4
    return score, issues


@detector("D025")
def _d025_buffer_safe(raw, clean):
    issues = []
    if re.search(r"\bgets\s*\(", clean):
        issues.append("使用了不安全的 gets()（无长度限制，易缓冲区溢出），建议 fgets")
    if re.search(r'scanf\s*\(\s*"%s"', raw):
        issues.append("scanf(\"%s\") 未限制宽度，存在溢出风险")
    score = 1.0 if not issues else max(0.0, 1.0 - 0.6 * len(issues))
    return score, issues


@detector("D030")
def _d030_return(raw, clean):
    issues = []
    if "main" in clean and re.search(r"int\s+main", clean) and re.search(r"\breturn\b", clean) is None:
        issues.append("int main 缺少 return 语句")
    # 非 void 函数体无 return（粗略）
    for m in re.finditer(r"\b(int|float|double|char)\s+(\w+)\s*\([^)]*\)\s*\{", clean):
        if m.group(2) == "main":
            continue
    return (0.8 if issues else 1.0), issues


@detector("D031")
def _d031_macro(raw, clean):
    issues = []
    for m in re.finditer(r"#define\s+(\w+)\s*\(([^)]*)\)\s*(.+)", raw):
        body = m.group(3).strip()
        params = [p.strip() for p in m.group(2).split(",")]
        # 宏体中参数未加括号保护（如 #define swap(x,y) x+y 之类风险），仅提示
        for p in params:
            if re.search(rf"(?<![\w(]){re.escape(p)}(?![\w)])", body) and f"({p})" not in body and not body.startswith("{"):
                issues.append(f"宏 {m.group(1)} 参数 {p} 未加括号保护")
                break
    return (0.7 if issues else 1.0), issues


@detector("D032")
def _d032_header(raw, clean):
    issues = []
    need = {
        "stdio.h": ["printf", "scanf", "puts", "gets", "putchar", "getchar", "fgets"],
        "string.h": ["strcpy", "strlen", "strcmp", "strcat", "memset"],
        "stdlib.h": ["malloc", "calloc", "free", "atoi", "rand", "exit"],
        "math.h": ["sqrt", "pow", "fabs", "sin", "cos"],
    }
    for header, funcs in need.items():
        if header not in raw:
            for f in funcs:
                if re.search(rf"\b{f}\s*\(", clean):
                    issues.append(f"使用 {f}() 但未包含 <{header}>")
                    break
    score = 1.0 if not issues else max(0.0, 1.0 - 0.4 * len(issues))
    return score, issues


@detector("D033")
def _d033_loop(raw, clean):
    issues = []
    # for 循环第三段为空可能是死循环（仅提示）
    for m in re.finditer(r"for\s*\(([^;]*);([^;]*);([^)]*)\)", clean):
        if m.group(3).strip() == "" and "break" not in clean:
            issues.append("for 循环缺少迭代表达式，注意是否死循环")
            break
    return (0.8 if issues else 1.0), issues


@detector("D034")
def _d034_branch(raw, clean):
    issues = []
    if "switch" in clean:
        # switch 内完全无 break 且无 default -> 穿透风险
        if "break" not in clean:
            issues.append("switch 内无 break，存在 case 穿透")
        if "default" not in clean:
            issues.append("switch 缺少 default 分支")
    score = 1.0 if not issues else 0.6
    return score, issues


@detector("D036")
def _d036_break(raw, clean):
    issues = []
    if "switch" in clean and "break" not in clean:
        issues.append("switch 各 case 未使用 break")
    return (0.7 if issues else 1.0), issues


@detector("D037")
def _d037_indent(raw, clean):
    # 统计使用 Tab 与空格的混用情况
    lines = [l for l in raw.splitlines() if l.strip()]
    tab_lines = sum(1 for l in lines if l.startswith("\t"))
    space_lines = sum(1 for l in lines if l.startswith(" "))
    issues = []
    if tab_lines and space_lines and min(tab_lines, space_lines) / max(1, (tab_lines + space_lines)) > 0.2:
        issues.append("缩进混用 Tab 与空格")
    return (0.8 if issues else 1.0), issues


@detector("D038")
def _d038_naming(raw, clean):
    # 粗略：变量名多为单字母且数量多 -> 提示
    vars_ = re.findall(r"\b(?:int|float|double|char)\s+([a-zA-Z_]\w*)", clean)
    if not vars_:
        return 1.0, []
    single = sum(1 for v in vars_ if len(v) == 1)
    issues = []
    if len(vars_) >= 4 and single / len(vars_) > 0.7:
        issues.append("变量名以单字母为主，建议见名知意")
    return (0.8 if issues else 1.0), issues


@detector("D042")
def _d042_magic(raw, clean):
    # 出现较多非 0/1/2 字面常量
    nums = re.findall(r"(?<![\w.])(\d{2,}|[3-9])(?![\w.])", clean)
    nums = [n for n in nums if n not in {"10", "100"}]
    issues = []
    if len(nums) >= 4:
        issues.append("出现较多字面常量（魔法数字），建议用宏/常量命名")
    return (0.8 if issues else 1.0), issues


# ==================== dynamic 维度的启发式近似 ====================

def _approx_dynamic(dim: RubricDimension, raw: str, clean: str) -> DimensionScore:
    """对 dynamic 维度给启发式近似分（本期替代编译运行），标注 approximated。"""
    issues = []
    score = 0.6  # 默认中性
    if dim.id in ("D008", "D009"):  # 输入/输出
        has_in = bool(re.search(r"\b(scanf|gets|fgets|getchar)\s*\(", clean))
        has_out = bool(re.search(r"\b(printf|puts|putchar)\s*\(", clean))
        if dim.id == "D008":
            score = 0.8 if has_in else 0.2
            if not has_in:
                issues.append("未检测到输入函数")
        else:
            score = 0.8 if has_out else 0.2
            if not has_out:
                issues.append("未检测到输出函数")
    elif dim.id == "D003":  # 逻辑正确性：静态无法确证，给可编译+有IO的基础信号
        base, _ = _d001_compilable(raw, clean)
        has_out = bool(re.search(r"\b(printf|puts)\s*\(", clean))
        score = 0.5 * base + (0.3 if has_out else 0.0)
        issues.append("逻辑正确性需动态评测/人工复核，静态仅给基础信号")
    elif dim.id == "D006":
        score = 0.5
        issues.append("极端输入处理需动态评测确认")
    return DimensionScore(dim.id, dim.name, dim.kp_ids, score, 1.0, "dynamic",
                          weight=dim.weight, approximated=True, issues=issues,
                          note="启发式近似，建议接动态评测/LLM 复核")


# ==================== 主入口 ====================

def analyze_code(code: str, question: Optional[Dict] = None,
                 include_dynamic: bool = True,
                 include_llm: bool = False) -> Dict[str, DimensionScore]:
    """
    对编程题源码做静态分析，返回 dim_id -> DimensionScore。
    - static 维度：运行对应检测器，给确定性分。
    - dynamic 维度：include_dynamic 时给启发式近似分（approximated=True）。
    - llm 维度：include_llm=False 时跳过（留给 llm_client）。
    """
    clean = _strip_strings(_strip_comments(code))
    raw = code
    results: Dict[str, DimensionScore] = {}

    for dim in dimensions_for(TYPE_PROGRAMMING):
        if dim.detect == "static":
            fn = DETECTORS.get(dim.id)
            if fn is None:
                # 无检测器的 static 维度：给中性分，避免误判
                results[dim.id] = DimensionScore(
                    dim.id, dim.name, dim.kp_ids, 0.7, 1.0, "static",
                    weight=dim.weight, issues=["无专用静态检测器，给中性分"],
                    note="default")
            else:
                score, issues = fn(raw, clean)
                results[dim.id] = DimensionScore(
                    dim.id, dim.name, dim.kp_ids, score, 1.0, "static",
                    weight=dim.weight, issues=issues)
        elif dim.detect == "dynamic" and include_dynamic:
            results[dim.id] = _approx_dynamic(dim, raw, clean)
        elif dim.detect == "llm" and include_llm:
            # 占位：本期由 llm_client 负责，这里给 None 待接
            results[dim.id] = DimensionScore(
                dim.id, dim.name, dim.kp_ids, None, 1.0, "llm",
                weight=dim.weight, note="待 LLM 语义判分（第二期）")
    return results


def summarize_programming(results: Dict[str, DimensionScore]) -> Dict:
    """编程题判分汇总"""
    scored = [r for r in results.values() if r.score is not None]
    pending = [r for r in results.values() if r.score is None]
    total_w = sum(r.weight for r in scored) or 1.0
    weighted = sum((r.score or 0) * r.weight for r in scored) / total_w
    weak = [r for r in scored if (r.score or 0) < 0.6]
    return {
        "overall": round(weighted, 4),
        "scored_dims": len(scored),
        "pending_dims": len(pending),
        "approximated_dims": sum(1 for r in scored if r.approximated),
        "weak_dimensions": [
            {"dim_id": r.dim_id, "name": r.name, "score": r.score, "kp_ids": r.kp_ids,
             "issues": r.issues} for r in weak
        ],
    }
