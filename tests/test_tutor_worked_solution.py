"""A local C integer-arithmetic derivation must never guess unsupported C."""
import copy

import pytest

from tutor.worked_solution import build_worked_solution


def solve(expression, **evidence):
    return build_worked_solution({"question_text": f"若 a 是 int 型，a = {expression}", **evidence})


def scripts(result):
    return "\n".join(step["script"] for step in result["steps"])


def test_current_question_has_concrete_division_then_remainder_steps():
    result = build_worked_solution({"question_text":
        "若 a 是 int 型变量，执行表达式 a = 25 / 3 % 3 后，a 的值是 ______。", "kp_ids": [12]})
    assert result["value"] == 2 and result["variable"] == "a"
    text = scripts(result)
    assert "25 / 3 = 8" in text and "8 % 3 = 2" in text
    assert text.index("25 / 3 = 8") < text.index("8 % 3 = 2")
    assert "左结合（从左向右分组）" in text and "不是因为左侧变量是 int" in text
    assert all(step["kp_ids"] == [12] for step in result["steps"])


@pytest.mark.parametrize("expression,expected", [
    ("34 / 5 % 4", 2), ("8 % 3 / 2", 1), ("2 + 3 * 4", 14),
    ("(2 + 3) * 4", 20), ("7 - 2 - 3", 2), ("7 - (2 - 3)", 8),
    ("-7 / 3", -2), ("7 / -3", -2), ("-7 / -3", 2),
    ("-7 % 3", -1), ("7 % -3", 1), ("-7 % -3", -1),
    ("+7 + (-2)", 5), ("0 / 3", 0), ("32767", 32767),
    ("-32767", -32767), ("- -3", 3),
])
def test_generic_constants_precedence_and_c99_negative_semantics(expression, expected):
    assert solve(expression)["value"] == expected


@pytest.mark.parametrize("question", [
    "int answer = 34 / 5 % 4;",
    "若 answer 为 int 型，answer = 34 / 5 % 4，则 answer 的值为？",
    "若 answer 是 int 型，answer = 34 / 5 % 4 后 answer 的值是（ ）。",
])
def test_unrelated_variable_and_explicit_value_suffix(question):
    result = build_worked_solution({"question_text": question})
    assert result["variable"] == "answer" and result["value"] == 2


@pytest.mark.parametrize("expression", [
    "25 / 3.0", "25 / 3e0", "25 / 3f", "25 / 3u", "25 / (float)3",
    "25 / (int)3", "3 + b", "abs(-3)", "3 ** 2", "3 // 2", "2 << 3",
    "7 & 3", "3 > 2", "1 ? 2 : 3", "1,2", "++3", "--3", "0x10", "010",
    "00", "0b10", "3 / 0", "3 % 0", "3 / (2 - 2)", "32768", "-32768",
    "32767 + 1", "32767 * 2", "(32767 + 1) - 1", "(3", "3)",
    "3; b = 4;", "3; printf(\"x\");", "3.0 % 2", "True", "False",
])
def test_unsupported_rhs_never_becomes_a_truncated_or_python_semantics_solution(expression):
    assert solve(expression) is None
    assert solve(expression + " 后，a 的值是 ______。") is None


@pytest.mark.parametrize("question", [
    "a = 25 / 3 % 3", "若 a 是 float 型，a = 25 / 3 % 3",
    "若 a 是 unsigned int 型，a = 25 / 3 % 3",
    "若 a 是 integer 型，a = 25 / 3 % 3", "若 a 是 int* 型，a = 25 / 3 % 3",
    "若 a 是 int 数组，a = 25 / 3 % 3", "若 a 是 int 型，obj.a = 3",
    "若 a 是 int 型数组，a = 25 / 3 % 3", "若 a 是 int 型指针，a = 25 / 3 % 3",
    "若 a 是 int 型变量数组，a = 25 / 3 % 3", "若 a 是 int 型，a为指针，a = 3",
    "若 a 是 int 型，b是float型，a = 3", "若 a 是 int 型，printf(\"x\")，a = 3",
    "若 a 是 int 型，b++；a = 3",
    "若 b 是 int 型，a = 25 / 3 % 3", "int a; a = 25 / 3 % 3;",
    "int a = 2; a = 25 / 3 % 3;", "int a += 2", "int a == 2",
    "int a = 2, b = 3;", "若 a 是 int 型，a = 3 后执行别的代码",
    "若 a 是 int 型，a = 3 后 b 的值为？", "```c\nint a = 3;\n```",
])
def test_missing_type_extra_statements_or_non_question_suffix_are_not_guessed(question):
    assert build_worked_solution({"question_text": question}) is None


def test_conflicting_reference_warns_and_never_modifies_scores_or_evidence():
    context = {"question_text": "int a = 25 / 3 % 3;", "student_answer": "3",
               "reference_answer": "3", "grading": {"score": 1, "correct": 1}}
    before = copy.deepcopy(context)
    result = build_worked_solution(context)
    assert result["reference_conflict"] is True
    assert "请教师复核" in scripts(result)
    assert "你的答案错误" not in scripts(result)
    assert context == before


def test_numeric_choice_reference_can_be_compared_but_missing_reference_is_not_invented():
    result = solve("25 / 3 % 3", reference_answer="B", options={"A": "2", "B": "3"})
    assert result["reference_conflict"] is True
    result = solve("25 / 3 % 3", reference_answer="B", options={"B": "2"})
    assert result["reference_conflict"] is False
    assert solve("25 / 3 % 3")["reference_conflict"] is False
    assert solve("25 / 3 % 3", reference_answer="9" * 5000)["reference_conflict"] is False


def test_depth_node_count_and_input_length_are_bounded():
    assert solve("(" * 300 + "1" + ")" * 300) is None
    assert solve(" + ".join(["1"] * 90)) is None
    assert solve(" " * 1100 + "1") is None
    assert build_worked_solution({"question_text": None}) is None
    assert build_worked_solution(None) is None
