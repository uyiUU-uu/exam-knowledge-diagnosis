"""Bounded, explanatory C99+ arithmetic checks, never a general C executor.

Only one explicitly ``int`` assignment to a pure decimal-constant expression
is supported. The intentionally small portable range prevents this helper
from making platform-specific overflow/type claims. Unsupported questions
return ``None`` and must be handled by the normal grounded tutor.
"""
import ast
import re
from typing import Any, Dict, Optional
from tutor.board import board_step


_LIMIT = 32767  # Every supported C int can represent [-32767, 32767].
_MAX_LENGTH = 1000
_MAX_NODES = 120
_MAX_DEPTH = 24
_OPERATORS = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*", ast.Div: "/", ast.Mod: "%"}


class _Unsupported(ValueError):
    pass


def _assignment(text):
    """Extract a whole RHS, without cutting off an unsupported token."""
    if not isinstance(text, str) or not text.strip() or len(text) > _MAX_LENGTH:
        return None
    text = text.strip()
    # Comparisons, additional assignments and multi-statement programs are
    # intentionally not candidates, even when one sub-expression is simple.
    if text.count("=") != 1 or any(char in text for char in "{}[]`"):
        return None
    match = re.search(r"(?<![A-Za-z0-9_.>])([A-Za-z_][A-Za-z0-9_]*)\s*=(?!=)", text)
    if not match:
        return None
    variable = match.group(1)
    prefix, remainder = text[:match.start()], text[match.end():].strip()
    if any(char in prefix for char in "*/%+-&|<>;；()\"'") or re.search(
            r"(?<![A-Za-z0-9_])(?:unsigned|signed|long|short|float|double|char)(?![A-Za-z0-9_])",
            prefix) or re.search(r"指针|数组", prefix):
        return None
    typed_declaration = bool(re.fullmatch(r"\s*int\s+", prefix))
    typed_prose = bool(re.search(
        rf"(?<![A-Za-z0-9_]){re.escape(variable)}\s*(?:是|为)\s*int(?![A-Za-z0-9_])\s*"
        r"(?:型(?:\s*变量)?|变量)?\s*(?=$|[，,。])", prefix))
    if not (typed_declaration or typed_prose):
        return None
    # A suffix has to be an explicit value question about this same variable.
    # In particular, '.' is never used as a generic expression terminator:
    # 25/3.0, scientific notation, and unsupported suffixes remain visible.
    suffix = re.search(
        rf"\s*;?\s*(?:之后|后|[，,]\s*(?:则\s*)?)\s*[，,]?\s*"
        rf"(?:变量\s*)?{re.escape(variable)}\s*的?\s*值\s*"
        r"(?:应(?:该)?\s*)?(?:是多少|为多少|等于|是|为)?\s*"
        r"(?:_+|＿+|\(\s*\)|（\s*）|[?？])?\s*[。.!！？?]?\s*$", remainder)
    if suffix:
        expression = remainder[:suffix.start()].strip()
    else:
        expression = remainder[:-1].strip() if remainder.endswith(";") else remainder
    if not expression or not re.fullmatch(r"[0-9\s()+*/%\-]+", expression):
        return None
    if any(operator in expression for operator in ("++", "--", "//", "**")):
        return None
    # C's leading-zero integer literals are octal, not decimal. Do not let
    # Python reinterpret or accidentally accept them as decimal constants.
    if any(len(number) > 1 and number.startswith("0") for number in re.findall(r"[0-9]+", expression)):
        return None
    return variable, expression


def _bounded(value):
    if type(value) is not int or not -_LIMIT <= value <= _LIMIT:
        raise _Unsupported("outside portable int range")
    return value


def _quotient(left, right):
    if right == 0:
        raise _Unsupported("division by zero")
    magnitude = abs(left) // abs(right)
    return -magnitude if (left < 0) != (right < 0) else magnitude


def _evaluate(node, trace, depth=0):
    if depth > _MAX_DEPTH:
        raise _Unsupported("expression too deep")
    if isinstance(node, ast.Constant):
        value = _bounded(node.value)
        return value, str(value)
    if isinstance(node, ast.UnaryOp) and type(node.op) in (ast.UAdd, ast.USub):
        operand, display = _evaluate(node.operand, trace, depth + 1)
        sign = "+" if isinstance(node.op, ast.UAdd) else "-"
        value = _bounded(operand if sign == "+" else -operand)
        rendered = f"({sign}{display})"
        trace.append({"operator": "unary" + sign, "operand": operand,
                      "value": value, "expression": rendered})
        return value, rendered
    if isinstance(node, ast.BinOp) and type(node.op) in _OPERATORS:
        left, left_text = _evaluate(node.left, trace, depth + 1)
        right, right_text = _evaluate(node.right, trace, depth + 1)
        operator = _OPERATORS[type(node.op)]
        if operator == "+":
            value = left + right
        elif operator == "-":
            value = left - right
        elif operator == "*":
            value = left * right
        elif operator == "/":
            value = _quotient(left, right)
        else:
            value = left - _quotient(left, right) * right
        value = _bounded(value)
        rendered = f"({left_text} {operator} {right_text})"
        trace.append({"operator": operator, "left": left, "right": right,
                      "value": value, "expression": rendered})
        return value, rendered
    # No eval, names, calls, powers, booleans, casts or other AST nodes.
    raise _Unsupported("unsupported expression")


def _numeric_reference(context):
    reference = context.get("reference_answer")
    options = context.get("options")
    if isinstance(reference, str) and isinstance(options, dict) and reference.strip() in options:
        reference = options[reference.strip()]
    if type(reference) is int:
        return reference
    if isinstance(reference, str) and len(reference.strip()) <= 12 and re.fullmatch(
            r"[+-]?(?:0|[1-9][0-9]*)", reference.strip()):
        return int(reference.strip())
    return None


def build_worked_solution(context: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Return concrete worked steps for a supported question, or ``None``.

    This is a local semantic derivation, not a compiler execution, verified
    answer key, or grading decision. It never mutates the supplied evidence.
    """
    if not isinstance(context, dict):
        return None
    assignment = _assignment(context.get("question_text"))
    if assignment is None:
        return None
    variable, expression = assignment
    try:
        tree = ast.parse(expression, mode="eval")
        if sum(1 for _ in ast.walk(tree)) > _MAX_NODES:
            return None
        trace = []
        value, grouped = _evaluate(tree.body, trace)
    except (SyntaxError, ValueError, TypeError, RecursionError):
        return None
    kp_ids = list(context.get("kp_ids") or [])
    steps = []

    def add(step_type, script, title=None, texts=()):
        steps.append(board_step(step_type, script, title=title, texts=texts, kp_ids=kp_ids))

    add("intro", f"咱们先看右侧 {expression}。想一想，应该从哪一步开始？先不急着报答案。")
    add("key_point", "先看操作数。右侧只含 int 能表示的十进制整型常量，按 C99 及以后的整数规则处理。"
        "重点是操作数的类型，不是因为左侧变量是 int，才把右侧的除法当成整数除法。",
        "操作数类型")
    operators = {item["operator"] for item in trace}
    group_rules = []
    if "(" in expression or ")" in expression:
        add("key_point", "先看括号。括号里的运算先分组，不能直接忽略括号。",
            "括号分组")
        group_rules.append("括号内表达式优先分组")
    if operators.intersection({"*", "/", "%"}):
        add("key_point", "乘法、除法、取余的优先级相同，按左结合（从左向右分组）组织。"
            "这里说的是分组规则，不是在给所有 C 表达式规定求值先后。",
            "优先级与结合性")
        present = [op for op in ("*", "/", "%") if op in operators]
        if len(present) > 1:
            separator = " 与 " if len(present) == 2 else "、"
            group_rules.append(separator.join(present) + " 同级，左结合")
        elif len([item for item in trace if item["operator"] in {"*", "/", "%"}]) > 1:
            group_rules.append(present[0] + " 按左结合分组")
    if operators.intersection({"+", "-"}) and operators.intersection({"*", "/", "%"}):
        add("key_point", "乘法、除法、取余比加减法优先。先处理高优先级的部分，再处理加减。",
            "优先级")
        group_rules.append("*、/、% 的优先级高于 +、-")
    elif operators.intersection({"+", "-"}):
        add("key_point", "加法和减法同级，也按左结合（从左向右分组）组织。",
            "结合性")
        if len([item for item in trace if item["operator"] in {"+", "-"}]) > 1:
            group_rules.append("+、- 同级，左结合")
    board_grouped = grouped[1:-1] if grouped.startswith("(") and grouped.endswith(")") else grouped
    group_board = [f"{variable} = {board_grouped}"]
    if group_rules:
        group_board.append("；".join(group_rules))
    add("key_point", f"把刚才的分组写出来，就是 {variable} = {grouped}。咱们按这个结构逐步算。",
        "运算分组", group_board)
    for index, item in enumerate(trace):
        prefix = "先" if index == 0 else "再"
        operator = item["operator"]
        if operator.startswith("unary"):
            description = "取正" if operator.endswith("+") else "取负"
            sign = "+" if operator.endswith("+") else "-"
            add("example", f"{prefix}对 {item['operand']} {description}，得到 {item['value']}。",
                "一元运算", (f"{sign}({item['operand']}) = {item['value']}",))
        elif operator == "/":
            if item["left"] >= 0 and item["right"] > 0:
                add("example", f"{prefix}算 {item['left']} / {item['right']}。"
                    f"咱们把 {item['left']} 想象成棋子的颗数，每 {item['right']} 颗分一组。能分出几整组？"
                    f"{item['left']} / {item['right']} = {item['value']}，能分出 {item['value']} 整组。",
                    "整数除法", (f"{item['left']} / {item['right']} = {item['value']}", "整数商向零截断"))
            else:
                add("example", f"{prefix}算 {item['left']} / {item['right']}。"
                    f"整数除法的商向零截断，所以 {item['left']} / {item['right']} = {item['value']}。",
                    "整数除法", (f"{item['left']} / {item['right']} = {item['value']}", "整数商向零截断"))
            add("key_point", "重点是整数除法只保留整数商，小数部分向零截断，不是四舍五入。",
                "整数商")
        elif operator == "%":
            quotient = _quotient(item["left"], item["right"])
            if item["left"] >= 0 and item["right"] > 0:
                add("example", f"接下来求剩余。把 {item['left']} 颗棋子每 {item['right']} 颗分一组。"
                    "完整分组后，还剩几颗？取余要找的是剩下的数量，不是完整组数。")
            add("example", f"{prefix}算 {item['left']} % {item['right']}：取余等于被除数减去商乘除数，"
                f"即 {item['left']} - ({quotient}) × ({item['right']}) = {item['value']}，"
                f"所以 {item['left']} % {item['right']} = {item['value']}。",
                "取余运算", (f"{item['left']} % {item['right']} = {item['value']}",
                             f"{item['left']} - ({quotient}) × ({item['right']}) = {item['value']}"))
        else:
            add("example", f"{prefix}算 {item['left']} {operator} {item['right']} = {item['value']}。",
                "中间结果", (f"{item['left']} {operator} {item['right']} = {item['value']}",))
    if any(item["operator"] == "/" for item in trace):
        add("common_mistake", "不要把整数除法得到的小数带入下一步；每次整数除法得到的商，"
            "才是后续运算实际使用的整数。",
            "易错点")
    reference = _numeric_reference(context)
    conflict = reference is not None and reference != value
    if conflict:
        add("common_mistake", f"本地按上述整数规则推得 {value}，但已有参考答案为 {reference}，"
            "两者不一致，请教师复核题干与参考答案；这段讲解不会修改已有批改结果。",
            "参考依据待复核", (f"本地推导：{value}；已有参考：{reference}", "存在差异，请教师复核"))
    add("summary", f"因此右侧结果是 {value}，赋值后 {variable} = {value}。"
        "这是按题面进行的本地规则推导，不表示执行过编译测试，也不替代正式评分。"
        "你能指出刚才最关键的运算规则吗？",
        "赋值结果", (f"{variable} = {value}",))
    return {"steps": steps, "expression": expression, "value": value,
            "variable": variable, "reference_conflict": conflict}
