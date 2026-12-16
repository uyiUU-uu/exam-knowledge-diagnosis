"""
C语言评分维度库（Rubric）
================================
方案阶段三的核心数据资产：把每类主观题（编程题 / 简答题）拆解为细粒度
「评分维度（考点）」，逐项绑定知识图谱 65 个知识点，供判分与知识点掌握分析消费。

设计要点：
- 每个维度是一个可独立评分、可回溯的考点（方案要求 >50 项，本库内置 55 项）。
- kp_ids 绑定知识图谱知识点：编程题维度绑定固定知识点；简答题维度 kp_ids 为空，
  判分时由题目自身的 kp_id 决定归属（见 dimension_mapper）。
- detect 标注主检测方式：
    static  静态分析（正则/启发式，由 code_analyzer 实现）
    dynamic 动态评测（沙箱编译运行；不可用时由规则近似兜底，见 code_analyzer）
    rule    评分细则规则判分（正则/统计规则，见 code_analyzer 与 answer_rules）
    manual  评分细则无法自动判定，转结构化人工复核
- 维度库是「数据」而非「代码常量」，支持随课程大纲增删；增删后只需保证
  kp_ids 引用有效知识点即可，无需改动判分主流程。
"""

from dataclasses import dataclass, field
from typing import List, Dict, Optional


@dataclass
class RubricDimension:
    """单个评分维度（考点）"""
    id: str                  # 维度编号，如 D001
    name: str                # 维度名称
    category: str            # 类别（见 CATEGORY_*）
    target_type: str         # 适用题型：programming / short_answer
    kp_ids: List[int]        # 绑定知识点；简答题维度为空（由题目决定）
    weight: float            # 权重（同类内归一）
    detect: str              # 主检测方式：static / dynamic / rule / manual
    description: str = ""    # 评分说明（给判分器的判分依据）


# 维度类别
CATEGORY_CORRECTNESS = "correctness"      # 正确性
CATEGORY_IO = "io"                        # 输入输出
CATEGORY_SYNTAX = "syntax_semantics"      # 语法语义
CATEGORY_C_SPECIFIC = "c_specific"        # C语言特有
CATEGORY_STRUCTURE = "structure"          # 结构
CATEGORY_QUALITY = "quality"              # 代码质量
CATEGORY_EXPRESSION = "expression"        # 简答题表述

TYPE_PROGRAMMING = "programming"
TYPE_SHORT_ANSWER = "short_answer"


def _d(id, name, category, target_type, kp_ids, weight, detect, desc=""):
    return RubricDimension(id, name, category, target_type, list(kp_ids), weight, detect, desc)


# ==================== 编程题维度（43 项） ====================

_PROGRAMMING_DIMS = [
    # ---------- 正确性类 ----------
    _d("D001", "可编译性", CATEGORY_CORRECTNESS, TYPE_PROGRAMMING, [2], 0.3, "static",
       "程序能否通过编译（有无致命语法错误导致无法编译）"),
    _d("D002", "语法正确性", CATEGORY_CORRECTNESS, TYPE_PROGRAMMING, [2], 0.4, "static",
       "语句/声明是否符合 C 语法（分号、括号配对、关键字拼写等）"),
    _d("D003", "逻辑正确性", CATEGORY_CORRECTNESS, TYPE_PROGRAMMING, [23], 2.0, "dynamic",
       "程序逻辑是否实现了题意要求的功能（有沙箱用例时按用例通过率判定，否则转人工）"),
    _d("D004", "算法选择合理性", CATEGORY_CORRECTNESS, TYPE_PROGRAMMING, [40], 0.8, "rule",
       "所选算法是否契合题意、是否过度复杂或低效"),
    _d("D005", "边界条件处理", CATEGORY_CORRECTNESS, TYPE_PROGRAMMING, [23], 1.2, "static",
       "循环边界、数组端点、临界值处理是否正确"),
    _d("D006", "空/极端输入处理", CATEGORY_CORRECTNESS, TYPE_PROGRAMMING, [20], 0.8, "dynamic",
       "对空输入、极值、非法输入是否有合理处理"),
    _d("D007", "递归终止条件", CATEGORY_CORRECTNESS, TYPE_PROGRAMMING, [33], 0.9, "static",
       "递归是否有正确且可达的基例，避免无限递归"),

    # ---------- 输入输出类 ----------
    _d("D008", "输入格式匹配", CATEGORY_IO, TYPE_PROGRAMMING, [20], 0.9, "dynamic",
       "scanf/gets 读取方式与题目输入约定是否一致（格式串、地址符 &）"),
    _d("D009", "输出格式匹配", CATEGORY_IO, TYPE_PROGRAMMING, [19], 0.9, "dynamic",
       "printf 输出内容与格式是否与题目要求一致"),
    _d("D010", "输出精度与分隔符", CATEGORY_IO, TYPE_PROGRAMMING, [19], 0.7, "static",
       "浮点精度、换行、空格、字段宽度等细节是否符合要求"),

    # ---------- 语法语义类 ----------
    _d("D011", "变量声明与初始化", CATEGORY_SYNTAX, TYPE_PROGRAMMING, [5], 0.9, "static",
       "变量是否先声明后使用、使用前是否初始化"),
    _d("D012", "数据类型选择", CATEGORY_SYNTAX, TYPE_PROGRAMMING, [4, 6, 7, 8], 0.7, "rule",
       "为数据选择合适类型（int/float/double/char 等）"),
    _d("D013", "类型转换正确性", CATEGORY_SYNTAX, TYPE_PROGRAMMING, [9], 0.7, "static",
       "隐式/显式类型转换是否符合预期，避免精度丢失或截断"),
    _d("D014", "运算符优先级", CATEGORY_SYNTAX, TYPE_PROGRAMMING, [18], 0.7, "rule",
       "复合表达式中优先级/结合性是否正确，必要时加括号"),
    _d("D015", "变量作用域", CATEGORY_SYNTAX, TYPE_PROGRAMMING, [34], 0.6, "static",
       "局部/全局变量作用域使用是否恰当，避免遮蔽与误用"),
    _d("D016", "表达式求值正确", CATEGORY_SYNTAX, TYPE_PROGRAMMING, [12], 0.7, "static",
       "算术/关系/逻辑表达式的书写与求值语义是否正确"),

    # ---------- C语言特有关键项 ----------
    _d("D017", "指针声明与初始化", CATEGORY_C_SPECIFIC, TYPE_PROGRAMMING, [42], 0.9, "static",
       "指针声明形式是否正确、是否初始化（避免未初始化指针）"),
    _d("D018", "指针解引用正确", CATEGORY_C_SPECIFIC, TYPE_PROGRAMMING, [43], 0.9, "rule",
       "* 解引用与 & 取地址的使用是否正确"),
    _d("D019", "指针与数组关系", CATEGORY_C_SPECIFIC, TYPE_PROGRAMMING, [44], 0.8, "rule",
       "指针访问数组元素的方式（下标/指针偏移）是否正确"),
    _d("D020", "数组越界风险", CATEGORY_C_SPECIFIC, TYPE_PROGRAMMING, [36], 1.3, "static",
       "下标是否可能越界（如 i<=n 访问 a[n]、负下标）"),
    _d("D021", "字符串结束符", CATEGORY_C_SPECIFIC, TYPE_PROGRAMMING, [50], 1.1, "static",
       "字符串是否正确以 '\\0' 结尾、手工构造字符串是否补结束符"),
    _d("D022", "字符串处理函数使用", CATEGORY_C_SPECIFIC, TYPE_PROGRAMMING, [52], 0.8, "static",
       "strcpy/strlen/strcmp/strcat 等使用是否正确（参数、返回值）"),
    _d("D023", "动态内存分配", CATEGORY_C_SPECIFIC, TYPE_PROGRAMMING, [48], 0.8, "static",
       "malloc/calloc 使用是否正确、是否检查返回值"),
    _d("D024", "内存释放配对", CATEGORY_C_SPECIFIC, TYPE_PROGRAMMING, [48], 0.9, "static",
       "malloc 与 free 是否配对，避免内存泄漏/重复释放"),
    _d("D025", "缓冲区安全", CATEGORY_C_SPECIFIC, TYPE_PROGRAMMING, [20, 51], 1.2, "static",
       "是否使用不安全的 gets、scanf 是否限制宽度（缓冲区溢出风险）"),
    _d("D026", "参数传递方式", CATEGORY_C_SPECIFIC, TYPE_PROGRAMMING, [31, 45], 0.8, "rule",
       "值传递/指针传递选择是否正确，需回写时是否传地址"),
    _d("D027", "数组名作实参", CATEGORY_C_SPECIFIC, TYPE_PROGRAMMING, [39], 0.7, "rule",
       "数组名作为函数实参传递首地址的语义理解是否正确"),
    _d("D028", "野指针/空指针", CATEGORY_C_SPECIFIC, TYPE_PROGRAMMING, [43], 0.9, "rule",
       "是否规避野指针、解引用前是否判空"),

    # ---------- 结构类 ----------
    _d("D029", "函数封装合理性", CATEGORY_STRUCTURE, TYPE_PROGRAMMING, [30], 0.7, "rule",
       "功能是否合理封装为函数，单一职责"),
    _d("D030", "返回值设计", CATEGORY_STRUCTURE, TYPE_PROGRAMMING, [31], 0.7, "static",
       "函数返回值类型与 return 语句是否匹配、是否有遗漏返回"),
    _d("D031", "宏定义正确性", CATEGORY_STRUCTURE, TYPE_PROGRAMMING, [63], 0.6, "static",
       "宏定义/宏替换是否正确使用（含括号保护）"),
    _d("D032", "头文件包含", CATEGORY_STRUCTURE, TYPE_PROGRAMMING, [63], 0.7, "static",
       "是否正确 #include 所需头文件（stdio/string/stdlib 等）"),
    _d("D033", "循环结构正确性", CATEGORY_STRUCTURE, TYPE_PROGRAMMING, [25, 27], 1.0, "static",
       "循环类型选择、循环变量更新、循环条件是否正确"),
    _d("D034", "分支结构完整性", CATEGORY_STRUCTURE, TYPE_PROGRAMMING, [23, 24], 0.8, "static",
       "if-else/switch 分支是否完整覆盖，else/switch 配对正确"),
    _d("D035", "模块化程度", CATEGORY_STRUCTURE, TYPE_PROGRAMMING, [30, 35], 0.6, "rule",
       "程序是否过度堆砌在 main 中、缺乏模块划分"),
    _d("D036", "break/continue 使用", CATEGORY_STRUCTURE, TYPE_PROGRAMMING, [28], 0.6, "static",
       "break/continue 使用是否正确（尤其 switch 穿透）"),

    # ---------- 代码质量类 ----------
    _d("D037", "代码缩进风格", CATEGORY_QUALITY, TYPE_PROGRAMMING, [2], 0.2, "static",
       "缩进是否一致、层次清晰"),
    _d("D038", "变量命名规范", CATEGORY_QUALITY, TYPE_PROGRAMMING, [3], 0.2, "static",
       "标识符命名是否见名知意、符合规范"),
    _d("D039", "注释质量", CATEGORY_QUALITY, TYPE_PROGRAMMING, [2], 0.2, "rule",
       "关键逻辑是否有恰当注释"),
    _d("D040", "算法复杂度", CATEGORY_QUALITY, TYPE_PROGRAMMING, [40], 0.3, "rule",
       "时间/空间复杂度是否合理，有无明显低效"),
    _d("D041", "代码可读性", CATEGORY_QUALITY, TYPE_PROGRAMMING, [2], 0.25, "rule",
       "整体可读性（结构、命名、注释综合）"),
    _d("D042", "魔法数字", CATEGORY_QUALITY, TYPE_PROGRAMMING, [5], 0.2, "static",
       "是否滥用字面常量，建议用宏/常量命名"),
    _d("D043", "代码健壮性", CATEGORY_QUALITY, TYPE_PROGRAMMING, [23], 0.9, "rule",
       "对异常输入/边界是否有防御性处理"),
]

# ==================== 简答题维度（12 项） ====================
# 简答题维度 kp_ids 为空：归属由题目自身的 kp_id 决定（dimension_mapper 处理）

_SHORT_ANSWER_DIMS = [
    _d("D101", "概念表述准确性", CATEGORY_EXPRESSION, TYPE_SHORT_ANSWER, [], 1.0, "manual",
       "对概念的定义/解释是否准确，有无知识性错误"),
    _d("D102", "关键术语使用", CATEGORY_EXPRESSION, TYPE_SHORT_ANSWER, [], 0.9, "rule",
       "是否使用了题目要求的关键术语/关键字"),
    _d("D103", "逻辑完整性", CATEGORY_EXPRESSION, TYPE_SHORT_ANSWER, [], 0.9, "manual",
       "论述逻辑是否完整、自洽"),
    _d("D104", "步骤完整性", CATEGORY_EXPRESSION, TYPE_SHORT_ANSWER, [], 0.9, "manual",
       "解题/说明步骤是否完整，有无跳步"),
    _d("D105", "反例/边界说明", CATEGORY_EXPRESSION, TYPE_SHORT_ANSWER, [], 0.7, "manual",
       "是否指出例外、边界或适用条件"),
    _d("D106", "表达清晰度", CATEGORY_EXPRESSION, TYPE_SHORT_ANSWER, [], 0.6, "manual",
       "表述是否清晰、条理分明"),
    _d("D107", "术语规范性", CATEGORY_EXPRESSION, TYPE_SHORT_ANSWER, [], 0.6, "manual",
       "专业术语书写是否规范"),
    _d("D108", "答非所问检测", CATEGORY_EXPRESSION, TYPE_SHORT_ANSWER, [], 0.9, "rule",
       "回答是否切题，有无答非所问"),
    _d("D109", "要点覆盖度", CATEGORY_EXPRESSION, TYPE_SHORT_ANSWER, [], 0.9, "rule",
       "参考答案要点的覆盖比例"),
    _d("D110", "举例恰当性", CATEGORY_EXPRESSION, TYPE_SHORT_ANSWER, [], 0.5, "manual",
       "所举例子是否恰当、有助于说明"),
    _d("D111", "结论正确性", CATEGORY_EXPRESSION, TYPE_SHORT_ANSWER, [], 0.9, "manual",
       "最终结论是否正确"),
    _d("D112", "篇幅合理性", CATEGORY_EXPRESSION, TYPE_SHORT_ANSWER, [], 0.4, "rule",
       "回答篇幅是否与分值相称（过短/留白判定）"),
]

# ==================== 数据源：优先 JSON，兜底内置常量 ====================
#
# 维度库是「数据」不是「代码」：把 55 项维度抽到 data/rubric.json，
# 教师直接改 JSON（增删维度 / 调权重 / 改检测方式）即生效，无需改动判分主流程
# ——这是方案「量规可配置」的最小落地，不引入 UI 配置器（与现有栈一致、零外部依赖）。
# JSON 缺失 / 解析失败时自动回退到上方内置常量，保证系统任何情况下都能运行。

import json
import os

_VALID_DETECT = ("static", "dynamic", "rule", "manual")
_VALID_TARGET = (TYPE_PROGRAMMING, TYPE_SHORT_ANSWER)

RUBRIC_JSON_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "rubric.json")

_BUILTIN: List[RubricDimension] = _PROGRAMMING_DIMS + _SHORT_ANSWER_DIMS

RUBRIC: List[RubricDimension] = []
_DIM_INDEX: Dict[str, RubricDimension] = {}
SOURCE: str = "builtin"          # 'json'=来自 data/rubric.json；'builtin'=内置兜底
RUBRIC_VERSION: str = "builtin"


def _dim_from_dict(d: Dict) -> Optional[RubricDimension]:
    """把 JSON 中的一条维度转为 RubricDimension；字段非法返回 None（跳过）。"""
    try:
        dim_id = str(d["id"]).strip()
        target = str(d["target_type"]).strip()
        detect = str(d.get("detect", "static")).strip()
        if not dim_id or target not in _VALID_TARGET or detect not in _VALID_DETECT:
            return None
        weight = float(d.get("weight", 1.0))
        if weight <= 0:
            return None
        kp_ids = [int(k) for k in (d.get("kp_ids") or [])]
        return RubricDimension(
            id=dim_id, name=str(d.get("name", "")), category=str(d.get("category", "")),
            target_type=target, kp_ids=kp_ids, weight=weight, detect=detect,
            description=str(d.get("description", "")),
        )
    except (KeyError, TypeError, ValueError):
        return None


def _load_from_json(path: str = RUBRIC_JSON_PATH) -> Optional[List[RubricDimension]]:
    """从 JSON 读维度库；文件不存在 / 无有效维度时返回 None（由调用方兜底）。"""
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    raw = data.get("dimensions") if isinstance(data, dict) else data
    if not isinstance(raw, list):
        return None
    dims, seen = [], set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        d = _dim_from_dict(item)
        if d is None or d.id in seen:      # 非法或 id 重复 -> 跳过
            continue
        seen.add(d.id)
        dims.append(d)
    return dims or None


def reload_rubric(path: Optional[str] = None) -> str:
    """重新加载维度库（改完 JSON 调用即生效，无需重启进程）。返回数据源标记。"""
    global RUBRIC, _DIM_INDEX, SOURCE, RUBRIC_VERSION
    p = path or RUBRIC_JSON_PATH
    dims = _load_from_json(p)
    if dims:
        RUBRIC = dims
        SOURCE = "json"
        try:
            with open(p, encoding="utf-8") as f:
                RUBRIC_VERSION = str(json.load(f).get("version", "1.0"))
        except Exception:
            RUBRIC_VERSION = "1.0"
    else:
        RUBRIC = list(_BUILTIN)
        SOURCE = "builtin"
        RUBRIC_VERSION = "builtin"
    _DIM_INDEX = {d.id: d for d in RUBRIC}
    return SOURCE


# 模块导入时初始化（JSON 优先，缺失则用内置 55 项）
reload_rubric()


def all_dimensions() -> List[RubricDimension]:
    """全部评分维度"""
    return list(RUBRIC)


def get_dimension(dim_id: str) -> Optional[RubricDimension]:
    """按编号取维度"""
    return _DIM_INDEX.get(dim_id)


def dimensions_for(target_type: str) -> List[RubricDimension]:
    """按题型取维度（programming / short_answer）"""
    return [d for d in RUBRIC if d.target_type == target_type]


def dimensions_by_category(target_type: Optional[str] = None) -> Dict[str, List[RubricDimension]]:
    """按类别分组；可选按题型过滤"""
    out: Dict[str, List[RubricDimension]] = {}
    for d in RUBRIC:
        if target_type and d.target_type != target_type:
            continue
        out.setdefault(d.category, []).append(d)
    return out


def static_detectable(target_type: str = TYPE_PROGRAMMING) -> List[RubricDimension]:
    """可由静态分析（code_analyzer）直接检测的维度"""
    return [d for d in dimensions_for(target_type) if d.detect == "static"]


def manual_dimensions(target_type: str) -> List[RubricDimension]:
    """评分细则无法自动判定、必须转人工复核的维度"""
    return [d for d in dimensions_for(target_type) if d.detect == "manual"]


def rubric_stats() -> Dict:
    """维度库统计"""
    return {
        "total": len(RUBRIC),
        "programming": len(dimensions_for(TYPE_PROGRAMMING)),
        "short_answer": len(dimensions_for(TYPE_SHORT_ANSWER)),
        "by_category": {k: len(v) for k, v in dimensions_by_category().items()},
        "static": len([d for d in RUBRIC if d.detect == "static"]),
        "manual": len([d for d in RUBRIC if d.detect == "manual"]),
        "dynamic": len([d for d in RUBRIC if d.detect == "dynamic"]),
        "rule": len([d for d in RUBRIC if d.detect == "rule"]),
        # 数据源：'json' 表示取自 data/rubric.json（教师可改即生效）
        "source": SOURCE,
        "version": RUBRIC_VERSION,
        "json_path": RUBRIC_JSON_PATH,
    }
