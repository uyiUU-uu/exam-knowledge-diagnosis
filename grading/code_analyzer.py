"""
编程题判分（方案阶段三 · 三路证据之「静态分析 + 评分细则规则判分」）
================================
按评分维度库（rubric）对 C 源码做确定性/启发式检测：
- detect=static 的维度：用正则 / 启发式规则给出 0~1 的确定性得分。
- detect=dynamic 的维度：沙箱不可用时给启发式近似分并标注 approximated=True，
  沙箱可用时由 grader 用真实用例通过率覆盖该维度。
- detect=rule 的维度：用可解释的规则组合给出评分细则分（method="rule"），
  每条规则命中的问题写入 issues，供教师复核时核对，不做不可解释的黑箱判断。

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
    score: Optional[float]          # 0~1；None 表示无法自动判定（待人工）
    max_score: float
    method: str                     # static / dynamic / rule / manual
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


@detector("D007")
def _d007_recursion_base(raw, clean):
    issues = []
    recursive = [name for name, _ in _functions(clean)
                 if len(re.findall(rf"\b{re.escape(name)}\s*\(", clean)) > 1]
    if recursive and not re.search(r"\bif\s*\(", clean):
        issues.append("存在递归调用但未见终止条件（if 基例）")
    return (0.5 if issues else 1.0), issues


@detector("D013")
def _d013_cast(raw, clean):
    issues = []
    floats = set(re.findall(r"\b(?:float|double)\s+(\w+)", clean))
    for var, expr in re.findall(r"\bint\s+(\w+)\s*=\s*([^;]+);", clean):
        hit_float = bool(re.search(r"\d+\.\d+", expr)) or any(
            re.search(rf"\b{re.escape(name)}\b", expr) for name in floats)
        if hit_float and "(int)" not in expr:
            issues.append(f"浮点值直接赋给整型变量 {var}，可能截断精度")
            break
    return (0.8 if issues else 1.0), issues


@detector("D015")
def _d015_scope(raw, clean):
    issues = []
    # 函数外声明（顶格）的全局变量被函数内同名局部变量遮蔽
    globals_ = [m.group(1) for m in re.finditer(
        r"(?m)^(?:int|float|double|char)\s+(\w+)\s*(?:=[^;]*)?;", clean)]
    locals_ = [m.group(1) for m in re.finditer(
        r"(?m)^[ \t]+(?:int|float|double|char)\s+(\w+)\s*(?:=[^;]*)?;", clean)]
    shadow = sorted(set(globals_) & set(locals_))
    if shadow:
        issues.append("局部变量遮蔽同名全局变量：" + "、".join(shadow[:3]))
    return (0.7 if issues else 1.0), issues


@detector("D016")
def _d016_expr(raw, clean):
    issues = []
    if re.search(r"\bif\s*\(\s*[\w\[\]\.]+\s*=[^=]", clean):
        issues.append("if 条件中使用赋值号 = 而非比较 ==，条件恒为真")
    return (0.4 if issues else 1.0), issues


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


# ==================== 评分细则规则判分（rule 维度） ====================
# rule 维度无法靠单条静态规则确证，用可解释的规则组合给出 0~1 的规则分，
# 结果标注 method="rule"；教师复核结论可覆盖该分数。

_FUNC_DEF = re.compile(
    r"^[ \t]*(?:void|int|float|double|char|long|short|unsigned|signed)"
    r"[\w \t\*]*?\b(\w+)\s*\(([^;{}]*)\)\s*\{", re.M)


def _functions(clean: str) -> List[Tuple[str, str]]:
    """粗略切出函数定义：[(函数名, 形参列表), ...]"""
    return [(m.group(1), m.group(2)) for m in _FUNC_DEF.finditer(clean)]


def _max_block_depth(clean: str) -> int:
    depth = deepest = 0
    for ch in clean:
        if ch == "{":
            depth += 1
            deepest = max(deepest, depth)
        elif ch == "}":
            depth = max(0, depth - 1)
    return deepest


def _code_lines(clean: str) -> int:
    return len([line for line in clean.splitlines() if line.strip()])


@detector("D004")
def _d004_algorithm(raw, clean):
    issues = []
    score = 1.0
    if _max_block_depth(clean) >= 5:
        score -= 0.3
        issues.append("嵌套层级过深（4 层以上），实现方式偏复杂")
    if _code_lines(clean) >= 120 and not _functions(clean)[1:]:
        score -= 0.2
        issues.append("代码偏长且未拆分函数，可考虑简化算法结构")
    if not re.search(r"\b(for|while|do)\b", clean) and _code_lines(clean) > 10:
        score -= 0.2
        issues.append("未见循环结构，注意是否覆盖题目要求的全部数据")
    return max(0.0, round(score, 3)), issues


@detector("D012")
def _d012_datatype(raw, clean):
    issues = []
    uses_float = bool(re.search(r"\b(float|double)\b", clean))
    float_fmt = bool(re.search(r"%[-0-9.]*[eEfgG]", raw))
    if uses_float and float_fmt:
        return 1.0, issues
    if uses_float and not float_fmt:
        issues.append("声明了浮点类型但输出未使用 %f 等浮点格式符")
        return 0.7, issues
    if float_fmt and not uses_float:
        issues.append("输出使用浮点格式符但未声明浮点类型")
        return 0.7, issues
    return 0.85, issues


@detector("D014")
def _d014_priority(raw, clean):
    issues = []
    for expr in re.finditer(r"[^;{}]*[+\-*/][^;{}]*", clean):
        text = expr.group(0)
        if not text.strip() or re.search(r"[()\"]", text):
            continue
        if len(re.findall(r"[+\-*/]", text)) >= 3:
            issues.append("存在多运算符复合表达式且未加括号，建议显式加括号明确优先级")
            break
    return (0.8 if issues else 1.0), issues


@detector("D018")
def _d018_deref(raw, clean):
    issues = []
    for call in re.finditer(r"scanf\s*\(\s*\"([^\"]*)\"\s*,([^;]*)\)", raw):
        specs = re.findall(r"%[0-9]*[a-zA-Z]", call.group(1))
        args = [a.strip() for a in call.group(2).split(",")]
        for spec, arg in zip(specs, args):
            if spec[-1] in "dfcu" and not arg.startswith("&") and not re.search(r"\[\s*\w*\s*\]$", arg):
                issues.append(f"scanf 读入 {arg} 时缺少取地址符 &")
                break
    return (0.5 if issues else 1.0), issues


@detector("D019")
def _d019_ptr_array(raw, clean):
    issues = []
    declares_array = bool(re.search(r"\b\w+\s*\[\s*\w*\s*\]", clean))
    declares_ptr = bool(re.search(r"\b(?:int|char|float|double)\s*\*\s*\w+", clean))
    uses_offset = bool(re.search(r"\*\s*\(\s*\w+\s*[+\-]", clean))
    if declares_ptr and declares_array and not uses_offset:
        # 未使用指针偏移访问数组属于正常写法，只给略低的中性规则分
        return 0.85, issues
    return 1.0, issues


@detector("D026")
def _d026_param(raw, clean):
    issues = []
    for name, params in _functions(clean):
        ptr_params = [p.strip() for p in params.split(",") if "*" in p]
        if not ptr_params:
            continue
        for call in re.finditer(rf"\b{re.escape(name)}\s*\(([^;]*)\)", clean):
            args = [a.strip() for a in call.group(1).split(",")]
            for index, _ in enumerate(ptr_params):
                if index >= len(args):
                    break
                arg = args[index]
                if re.fullmatch(r"[A-Za-z_]\w*", arg):
                    issues.append(f"调用 {name} 时实参 {arg} 未取地址，指针形参无法回写")
                    break
            if issues:
                break
        if issues:
            break
    return (0.6 if issues else 1.0), issues


@detector("D027")
def _d027_array_arg(raw, clean):
    arrays = set(re.findall(r"\b(?:int|char|float|double)\s+(\w+)\s*\[", clean))
    for name, params in _functions(clean):
        if "*" not in params:
            continue
        for call in re.finditer(rf"\b{re.escape(name)}\s*\(([^;]*)\)", clean):
            args = [a.strip() for a in call.group(1).split(",")]
            if any(arg in arrays for arg in args):
                return 1.0, []       # 数组名直接作实参，首地址语义正确
    return (0.85 if arrays else 1.0), []


@detector("D028")
def _d028_null_ptr(raw, clean):
    issues = []
    if re.search(r"\b(malloc|calloc)\s*\(", clean) and "NULL" not in clean:
        issues.append("动态分配后未判断空指针就直接使用")
    for decl in re.finditer(r"\b(?:int|char|float|double)\s*\*\s*(\w+)\s*;", clean):
        var = decl.group(1)
        if re.search(rf"\*\s*{re.escape(var)}\s*=", clean):
            issues.append(f"指针 {var} 未初始化即被解引用赋值")
            break
    return (0.5 if issues else 1.0), issues


@detector("D029")
def _d029_encapsulation(raw, clean):
    others = [name for name, _ in _functions(clean) if name != "main"]
    if others:
        return 1.0, []
    if _code_lines(clean) >= 15:
        return 0.6, ["全部逻辑写在 main 中，未按功能封装函数"]
    return 0.85, []


@detector("D035")
def _d035_modularity(raw, clean):
    count = len(_functions(clean))
    if count >= 3:
        return 1.0, []
    if count == 2:
        return 0.9, []
    if count == 1:
        return 0.7, ["只有 main 一个函数，模块化程度偏低"]
    return 0.8, ["未识别到函数定义结构，请人工确认"]


@detector("D039")
def _d039_comment(raw, clean):
    total = _code_lines(raw)
    comments = len(re.findall(r"//[^\n]*", raw)) + len(re.findall(r"/\*[\s\S]*?\*/", raw))
    if total <= 8:
        return 1.0, []
    if comments == 0:
        return 0.4, ["关键逻辑没有任何注释"]
    if comments / total < 0.05:
        return 0.7, ["注释过少，建议补充关键步骤说明"]
    return 1.0, []


@detector("D040")
def _d040_complexity(raw, clean):
    depth = _max_block_depth(clean)
    if depth >= 5:
        return 0.6, ["嵌套层级较深，时间或空间开销偏大"]
    if depth == 4:
        return 0.8, ["存在三层嵌套结构，注意复杂度"]
    return 1.0, []


@detector("D041")
def _d041_readability(raw, clean):
    parts = [_d037_indent(raw, clean), _d038_naming(raw, clean), _d039_comment(raw, clean)]
    score = round(sum(p[0] for p in parts) / len(parts), 3)
    issues = [issue for p in parts for issue in p[1]]
    return score, issues


@detector("D043")
def _d043_robustness(raw, clean):
    has_input = bool(re.search(r"\b(scanf|gets|fgets|getchar)\s*\(", clean))
    has_check = bool(re.search(r"if\s*\([^)]*(==\s*NULL|!=\s*NULL|<=\s*0|<\s*0|==\s*0|EOF)", clean))
    if has_input and not has_check:
        return 0.75, ["读取输入后未做有效性判断（返回值或边界检查）"]
    return 1.0, []


# ==================== dynamic 维度的启发式近似 ====================

def _approx_dynamic(dim: RubricDimension, raw: str, clean: str) -> DimensionScore:
    """对 dynamic 维度给启发式近似分（沙箱不可用时替代编译运行），标注 approximated。"""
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
                          note="启发式近似，建议接动态评测或人工复核")


# ==================== 主入口 ====================

def analyze_code(code: str, question: Optional[Dict] = None,
                 include_dynamic: bool = True) -> Dict[str, DimensionScore]:
    """
    对编程题源码做静态与规则分析，返回 dim_id -> DimensionScore。
    - static / rule 维度：运行对应检测器，给确定性分或评分细则规则分。
    - dynamic 维度：include_dynamic 时给启发式近似分（approximated=True），
      沙箱可用时由 grader 用真实用例通过率覆盖。
    """
    clean = _strip_strings(_strip_comments(code))
    raw = code
    results: Dict[str, DimensionScore] = {}

    for dim in dimensions_for(TYPE_PROGRAMMING):
        if dim.detect in ("static", "rule"):
            fn = DETECTORS.get(dim.id)
            if fn is None:
                # 无检测器的维度：给中性分并标注 default，由 grader 转人工
                results[dim.id] = DimensionScore(
                    dim.id, dim.name, dim.kp_ids, 0.7, 1.0, dim.detect,
                    weight=dim.weight, issues=["无专用检测规则，给中性分"],
                    note="default")
            else:
                score, issues = fn(raw, clean)
                results[dim.id] = DimensionScore(
                    dim.id, dim.name, dim.kp_ids, score, 1.0, dim.detect,
                    weight=dim.weight, issues=issues)
        elif dim.detect == "dynamic" and include_dynamic:
            results[dim.id] = _approx_dynamic(dim, raw, clean)
        else:
            results[dim.id] = DimensionScore(
                dim.id, dim.name, dim.kp_ids, None, 1.0, "manual",
                weight=dim.weight, note="需人工按评分细则复核")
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
