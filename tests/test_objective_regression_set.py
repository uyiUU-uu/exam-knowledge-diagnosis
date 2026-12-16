"""客观题判分回归集：单选/多选/判断/填空的边界用例必须与预期完全一致。"""
import json
import os

import pytest

from grading.objective_grader import grade_objective

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SET_PATH = os.path.join(PROJECT_ROOT, "data", "objective_regression_set.json")

with open(SET_PATH, encoding="utf-8") as f:
    CASES = json.load(f)["cases"]


@pytest.mark.parametrize("case", CASES, ids=[c["case_id"] for c in CASES])
def test_objective_regression_case(case):
    result = grade_objective(dict(case["question"]), case["answer"])
    expect = case["expect"]
    assert bool(result.needs_review) is bool(expect["needs_review"]), (
        f"{case['case_id']}（{case['note']}）降级判定不符：{result.detail}")
    if not expect["needs_review"]:
        assert result.correct == expect["correct"], (
            f"{case['case_id']}（{case['note']}）判分不符：{result.detail}")
