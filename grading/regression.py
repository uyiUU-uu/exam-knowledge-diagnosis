"""
客观题判分回归集验证（方案指标「客观题 100%」的可复现验证）
================================
用一组确定性用例（data/objective_regression_set.json，无需教师标注）回归测试客观题
判分引擎，产出三个可验收的口径化指标：

    判定准确率     = 与预期一致的自主判定用例 / 自主判定用例   -> 要求 = 1.0（100%）
    自动判定覆盖率 = 自主判定用例 / 全部用例
    降级正确率     = 正确转人工的用例 / 应转人工用例

设计要点（与 objective_grader 的承诺一致）：
- 「自主判定」= 引擎给出明确 对/错 的题；
- 「应转人工」= 空白/无法识别/题库异常，引擎不应猜测；
- 因此「判定准确率」只统计引擎自主判定的部分，低置信度题不计入分母，
  这正是「凡自动判定的题，结果 100% 正确」的可验证形式。

用法：
    python -m grading.regression                 # 命令行打印结果
    from grading.regression import run_objective_regression
"""

from typing import List, Dict, Optional
import json
import os

from .objective_grader import grade_objective

REGRESSION_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data", "objective_regression_set.json")


def load_cases(path: str = REGRESSION_PATH) -> List[Dict]:
    """读取回归用例；文件缺失/损坏时返回空列表。"""
    if not os.path.exists(path):
        return []
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return []
    cases = data.get("cases") if isinstance(data, dict) else data
    return cases if isinstance(cases, list) else []


def run_objective_regression(path: str = REGRESSION_PATH) -> Dict:
    """运行客观题回归集，返回指标与逐例明细。"""
    cases = load_cases(path)

    auto_total = auto_pass = 0          # 应自主判定
    review_total = review_pass = 0      # 应转人工
    details: List[Dict] = []

    for c in cases:
        cid = str(c.get("case_id", ""))
        q = c.get("question") or {}
        ans = c.get("answer")
        exp = c.get("expect") or {}
        exp_review = bool(exp.get("needs_review"))
        exp_correct = exp.get("correct")

        try:
            res = grade_objective(q, ans, max_score=float(q.get("score", 1.0)))
            got_correct = res.correct
            got_review = bool(res.needs_review)
            err = None
        except Exception as e:                      # 引擎异常不应中断整体回归
            got_correct, got_review, err = None, None, f"{type(e).__name__}: {e}"

        if exp_review:
            review_total += 1
            ok = (err is None) and (got_review is True)
            review_pass += 1 if ok else 0
        else:
            auto_total += 1
            ok = (err is None) and (got_review is False) and (got_correct == exp_correct)
            auto_pass += 1 if ok else 0

        details.append({
            "case_id": cid, "qtype": c.get("qtype", ""), "note": c.get("note", ""),
            "expected_correct": exp_correct, "expected_review": exp_review,
            "got_correct": got_correct, "got_review": got_review,
            "pass": ok, "error": err,
        })

    judgment_accuracy = (auto_pass / auto_total) if auto_total else None
    coverage = (auto_total / len(cases)) if cases else None
    review_accuracy = (review_pass / review_total) if review_total else None

    return {
        "ok": bool(cases),
        "total": len(cases),
        "auto_total": auto_total,
        "auto_pass": auto_pass,
        "review_total": review_total,
        "review_pass": review_pass,
        "judgment_accuracy": round(judgment_accuracy, 4) if judgment_accuracy is not None else None,
        "coverage": round(coverage, 4) if coverage is not None else None,
        "review_accuracy": round(review_accuracy, 4) if review_accuracy is not None else None,
        # 达标判定：自主判定 100% 正确 + 应转人工项全部正确转人工
        "pass_all": bool(cases) and auto_pass == auto_total and review_pass == review_total,
        "target": 1.0,
        "failed": [d for d in details if not d["pass"]],
        "details": details,
    }


def main():
    r = run_objective_regression()
    if not r["ok"]:
        print("未找到回归用例，请确认 data/objective_regression_set.json 存在")
        return
    print("=" * 56)
    print("客观题判分回归集验证")
    print("-" * 56)
    print(f"用例总数          : {r['total']}")
    print(f"自主判定用例      : {r['auto_total']}（通过 {r['auto_pass']}）")
    print(f"应转人工用例      : {r['review_total']}（通过 {r['review_pass']}）")
    print(f"判定准确率        : {r['judgment_accuracy']}  (目标 {r['target']})")
    print(f"自动判定覆盖率    : {r['coverage']}")
    print(f"降级正确率        : {r['review_accuracy']}")
    print(f"总体判定          : {'✅ 通过' if r['pass_all'] else '❌ 未通过'}")
    print("=" * 56)
    if r["failed"]:
        print("失败用例：")
        for d in r["failed"]:
            print(f"  {d['case_id']} {d['qtype']} [{d['note']}] "
                  f"期望 correct={d['expected_correct']}/{d['expected_review']} "
                  f"实际 correct={d['got_correct']}/{d['got_review']}"
                  + (f" 错误={d['error']}" if d.get("error") else ""))


if __name__ == "__main__":
    main()
