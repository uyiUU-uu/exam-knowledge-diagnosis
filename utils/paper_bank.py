# -*- coding: utf-8 -*-
"""期末试卷题库与批改（"上传写作结果直接批改"的落地实现）。

与既有批改链路（grading/）的关系
--------------------------------
既有 `grading/` 是为**系统内题库**（data/exam_bank.py 的 J/F/P/S 题号）设计的，
入口要求「学号 + Q001 式题号」。而真实期末试卷是另一套东西：题号 1–35、
含单选（既有题库根本没有）、多空填空、编程题带参考代码，且题目从未入库。

本模块补齐这一层：
    试卷 JSON（data/exam_papers/*.json） → 题面 → 学生作答 → 判分 → 按 kp 聚合

判分策略（诚实标注，不假装全能）
- 单选：字母精确匹配，确定性判分。
- 填空：**逐空**比对，支持数值和显式等价答案；C 标识符区分大小写，
  字符串保留内部空白；按确定判对的空给部分分，歧义转复核。
- 编程：静态分析只提供审阅证据；完整量规及核心逻辑未经验证时，
  正式分数为空、标记待复核，不进入总分和知识点掌握度。
- 题面残缺的题（complete=False）：**不参与判分**，明确列入 skipped 并说明原因，
  绝不按 0 分计入（否则会把"题面缺失"算成"学生不会"）。

数据安全：本模块只写 `data/paper_results/`，**不触碰** progress_data.json /
grade_records.json / review_queue.json，也不并入认知诊断（避免污染既有 252 人底座）。
"""
import json
import copy
import math
import os
import sys
import time
from typing import Any, Dict, List, Optional

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.append(_ROOT)

PAPERS_DIR = os.path.join(_ROOT, "data", "exam_papers")
RESULTS_DIR = os.path.join(_ROOT, "data", "paper_results")

TYPE_LABEL = {"choice": "单选", "fill": "填空", "programming": "编程"}
WEAK_THRESHOLD = 0.60          # 题内正确率低于此值视为该知识点薄弱


class PaperError(Exception):
    """试卷相关错误基类。"""


class PaperNotFound(PaperError):
    pass


# ==================== 读取 ====================

def list_papers() -> List[Dict]:
    if not os.path.isdir(PAPERS_DIR):
        return []
    out = []
    for fn in sorted(os.listdir(PAPERS_DIR)):
        if not fn.endswith(".json") or fn.endswith(".kp_map.json"):
            continue
        try:
            p = load_paper(fn[:-5])
        except PaperError:
            continue
        out.append({
            "paper_id": p["paper_id"], "title": p["title"], "source": p.get("source"),
            "question_count": p["question_count"],
            "complete_count": p["complete_count"],
            "incomplete_nos": p.get("incomplete_nos", []),
            "stated_total_score": p.get("stated_total_score"),
            "kp_count": len({q["kp_id"] for q in p["questions"] if q.get("kp_id")}),
        })
    return out


def load_paper(paper_id: str) -> Dict:
    path = os.path.join(PAPERS_DIR, f"{paper_id}.json")
    if not os.path.exists(path):
        raise PaperNotFound(f"试卷不存在: {paper_id}")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def paper_view(paper_id: str) -> Dict:
    """给学生看的题面：**剔除答案与参考代码**，避免泄题。"""
    p = load_paper(paper_id)
    qs = []
    for q in p["questions"]:
        item = {"no": q["no"], "type": q["type"], "type_label": TYPE_LABEL[q["type"]],
                "stem": q["stem"], "score": q.get("score"),
                "kp_id": q.get("kp_id"), "kp_name": q.get("kp_name"),
                "chapter": q.get("chapter"), "complete": q["complete"]}
        if not q["complete"]:
            item["incomplete_reason"] = q.get("incomplete_reason")
        if q["type"] == "choice":
            item["options"] = q["options"]
        if q["type"] == "fill":
            item["blank_count"] = q["blank_count"]
        if q["type"] == "programming":
            item["language"] = "c"
        qs.append(item)
    return {"paper_id": p["paper_id"], "title": p["title"], "source": p.get("source"),
            "sections": p["sections"], "question_count": p["question_count"],
            "complete_count": p["complete_count"], "incomplete_nos": p.get("incomplete_nos", []),
            "stated_total_score": p.get("stated_total_score"), "questions": qs}


# ==================== 判分 ====================

def _grade_choice(q: Dict, ans: Any) -> Dict:
    from grading.objective_grader import grade_choice
    full = float(q.get("score") or 0)
    result = grade_choice({**q, "type": "single_choice"}, ans, full)
    pending = result.needs_review or result.correct is None
    return {"correct": None if pending else bool(result.correct),
            "score": None if pending else result.score,
            "max": full, "your": ans, "expected": result.expected,
            "pending": pending, "needs_review": pending, "note": result.detail}


def _grade_fill(q: Dict, ans: Any) -> Dict:
    from grading.objective_grader import grade_fill
    groups: List[List[str]] = q.get("answer_groups") or []
    given = ans if isinstance(ans, (list, tuple)) else ([ans] if ans not in (None, "") else [])
    full = float(q.get("score") or 0)
    hits, detail, pending = [], [], not bool(groups)
    for i, alts in enumerate(groups):
        value = given[i] if i < len(given) else ""
        proxy = {**q, "answer": alts[0] if alts else "", "equivalents": alts[1:]}
        result = grade_fill(proxy, value)
        review = result.needs_review or result.correct is None
        pending = pending or review
        hits.append(result.correct == 1 and not review)
        detail.append({"blank": i + 1, "your": str(given[i]) if i < len(given) else "",
                       "accepted": alts, "correct": None if review else bool(result.correct),
                       "pending": review, "note": result.detail})
    n, tot = sum(hits), max(1, len(groups))
    return {"correct": None if pending else n == len(groups),
            "score": None if pending else round(full * n / tot, 4), "max": full,
            "blanks": detail, "blank_hit": f"{n}/{len(groups)}",
            "pending": pending, "needs_review": pending,
            "note": "作答或标准答案无法唯一判定，待复核" if pending else None}


def _grade_programming(q: Dict, code: Any, paper_id: str) -> Dict:
    """编程题：保留静态证据，完整且已验证的评分才可正式计分。"""
    from grading.dimension_mapper import programming_overall, scoring_completeness, valid_score
    from grading.rubric import dimensions_for, TYPE_PROGRAMMING
    required = dimensions_for(TYPE_PROGRAMMING)
    full = float(q.get("score") or 0)
    src = str(code or "")
    if not src.strip():
        return {"correct": None, "score": None, "max": full, "pending": True,
                "note": "未作答（空白源码），待复核", "llm_used": False, "dimensions": {},
                "provisional_score": None,
                "scoring_status": scoring_completeness({}, required, ("D003",))}
    try:
        from grading.code_analyzer import analyze_code
        proxy = {"id": f"paper:{paper_id}:{q['no']}", "type": "programming",
                 "kp_id": q.get("kp_id"), "stem": q.get("stem", "")}
        dims = analyze_code(src, proxy, include_dynamic=True, include_llm=False)
        overall = programming_overall(dims)
        status = scoring_completeness(dims, required, ("D003",))
    except Exception as exc:                       # noqa: BLE001
        return {"correct": None, "score": None, "max": full, "pending": True,
                "note": f"静态分析不可用（{type(exc).__name__}），转人工", "llm_used": False,
                "dimensions": {}, "provisional_score": None,
                "scoring_status": scoring_completeness({}, required, ("D003",))}
    dim_out = {k: {"score": round(v.score, 4) if valid_score(v.score) else None,
                   "issues": list(v.issues or [])[:3], "method": v.method,
                   "approximated": v.approximated, "weight": v.weight, "note": v.note}
               for k, v in dims.items()}
    pending = overall is None or not status["complete"]
    return {"correct": None if pending else overall >= WEAK_THRESHOLD,
            "score": None if pending else round(full * overall, 4), "max": full,
            "pending": pending, "note": "静态分析仅供审阅，缺少完整且已验证的评分证据，待复核" if pending else None,
            "llm_used": False, "dimensions": dim_out, "scoring_status": status,
            "provisional_score": round(full * overall, 4) if overall is not None else None}


# ==================== 交卷批改 ====================

def grade(paper_id: str, answers: Dict[str, Any], student_id: Optional[str] = None) -> Dict:
    """批改一份试卷作答。

    answers: {"1": "A", "16": ["b", "b", "b"], "34": "代码文本"}
    """
    paper = load_paper(paper_id)
    items, skipped = [], []
    norm_answers = {str(k): v for k, v in (answers or {}).items()}

    for q in paper["questions"]:
        no = str(q["no"])
        given = norm_answers.get(no)
        base = {"no": q["no"], "type": q["type"], "type_label": TYPE_LABEL[q["type"]],
                "kp_id": q.get("kp_id"), "kp_name": q.get("kp_name"),
                "chapter": q.get("chapter"), "complete": q["complete"]}

        if not q["complete"]:
            skipped.append({"no": q["no"], "type_label": TYPE_LABEL[q["type"]],
                            "kp_name": q.get("kp_name"),
                            "reason": "题面残缺（文档内代码断裂），暂停批改",
                            "detail": q.get("incomplete_reason")})
            items.append({**base, "graded": False, "correct": None, "score": 0.0, "max": 0.0,
                          "pending": False, "note": "题面残缺·暂停批改"})
            continue
        if q["type"] == "choice":
            r = _grade_choice(q, given)
        elif q["type"] == "fill":
            r = _grade_fill(q, given)
        else:
            r = _grade_programming(q, given, paper_id)
        items.append({**base, "graded": True, **r})

    graded = [it for it in items if it["graded"]]
    pending_nos = [it["no"] for it in graded if not _confirmed(it)]

    by_section = []
    for sec in paper["sections"]:
        nos = set(sec["question_nos"])
        sub = [it for it in graded if it["no"] in nos]
        by_section.append({"title": sec["title"], "type": sec["type"],
                           "question_count": len(sub), "question_nos": sec["question_nos"],
                           **_score_summary(sub)})

    kp_summary, weak = _kp_summary(graded)

    return {
        "paper_id": paper["paper_id"], "title": paper["title"],
        "student_id": str(student_id) if student_id is not None else None,
        "submitted_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "score": {**_score_summary(graded),
                  "stated_total_score": paper.get("stated_total_score")},
        "by_section": by_section,
        "items": items,
        "kp_summary": kp_summary,
        "weak_kps": weak,
        "skipped": skipped,
        "pending_nos": pending_nos,
        "pending_kps": _pending_kps(graded),
        "llm_used": False,
        "diagnosis_merged": False,
        "notes": [
            "编程题静态分析仅供审阅；待复核题不计入正式总分、班级均分或知识点掌握度。",
            "本结果仅写入 data/paper_results/，未并入认知诊断底座，不污染既有学情数据。",
        ],
    }


def _confirmed(item: Dict) -> bool:
    score, full = item.get("score"), item.get("max")
    return (not any(item.get(k) for k in ("pending", "needs_review", "provisional"))
            and item.get("correct") in (0, 1) and _finite_number(score)
            and _finite_number(full) and 0 <= score <= full)


def _finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _score_summary(items: List[Dict]) -> Dict:
    confirmed = [it for it in items if _confirmed(it)]
    got = sum(it["score"] for it in confirmed)
    judged_full = sum(it["max"] for it in confirmed)
    full = sum(it["max"] for it in items)
    pending = len(items) - len(confirmed)
    return {"got": None if pending else round(got, 4), "full": round(full, 4),
            "accuracy": round(got / full, 4) if full and not pending else None,
            "judged_got": round(got, 4), "judged_full": round(judged_full, 4),
            "judged_accuracy": round(got / judged_full, 4) if judged_full else None,
            "judged_count": len(confirmed), "pending_count": pending}


def _pending_kps(items: List[Dict]) -> List[Dict]:
    pending = {}
    for item in items:
        kp = item.get("kp_id")
        if kp and not _confirmed(item):
            row = pending.setdefault(kp, {"kp_id": kp, "kp_name": item.get("kp_name"),
                                          "chapter": item.get("chapter"), "pending_nos": []})
            row["pending_nos"].append(item["no"])
    return list(pending.values())


def _kp_summary(graded: List[Dict]):
    agg: Dict[int, Dict] = {}
    for it in graded:
        kp = it.get("kp_id")
        if not kp or it["max"] <= 0 or not _confirmed(it):
            continue
        a = agg.setdefault(kp, {"kp_id": kp, "kp_name": it.get("kp_name"),
                                "chapter": it.get("chapter"),
                                "got": 0.0, "full": 0.0, "question_nos": [], "correct_nos": []})
        a["got"] += it["score"]
        a["full"] += it["max"]
        a["question_nos"].append(it["no"])
        if it.get("correct"):
            a["correct_nos"].append(it["no"])

    summary, weak = [], []
    for kp, a in agg.items():
        mastery = round(a["got"] / a["full"], 4) if a["full"] else 0.0
        row = {"kp_id": kp, "kp_name": a["kp_name"], "chapter": a["chapter"],
               "mastery": mastery, "got": round(a["got"], 4), "full": round(a["full"], 4),
               "question_nos": sorted(a["question_nos"]),
               "correct_nos": sorted(a["correct_nos"]),
               "weak": mastery < WEAK_THRESHOLD}
        summary.append(row)
        if row["weak"]:
            weak.append(row)
    summary.sort(key=lambda r: r["mastery"])
    weak.sort(key=lambda r: r["mastery"])
    return summary, weak


# ==================== 结果落盘 ====================

def save_result(result: Dict) -> str:
    os.makedirs(RESULTS_DIR, exist_ok=True)
    path = os.path.join(RESULTS_DIR, f"{result['paper_id']}.jsonl")
    with open(path, "a", encoding="utf-8") as f:      # append-only，保留交卷历史
        f.write(json.dumps(result, ensure_ascii=False) + "\n")
    return path


def _verified_programming(item: Dict) -> bool:
    """历史结果必须保留可验证的完整量规证据，不能仅相信旧 pending 标记。"""
    from types import SimpleNamespace
    from grading.dimension_mapper import scoring_completeness
    from grading.rubric import dimensions_for, TYPE_PROGRAMMING
    if not (item.get("scoring_status") or {}).get("complete"):
        return False
    dims = {}
    for key, value in (item.get("dimensions") or {}).items():
        if isinstance(value, dict):
            dims[key] = SimpleNamespace(score=value.get("score"), weight=value.get("weight"),
                                        method=value.get("method"), approximated=value.get("approximated", True))
    return scoring_completeness(dims, dimensions_for(TYPE_PROGRAMMING), ("D003",))["complete"]


def _read_result(result: Dict) -> Dict:
    """非写入适配旧静态估分；原始历史文件保持不变。"""
    if not isinstance(result.get("items"), list):
        return result
    result = copy.deepcopy(result)
    for item in result["items"]:
        if not item.get("graded"):
            continue
        if item.get("type") == "programming" and not _verified_programming(item):
            if "provisional_score" not in item:
                item["provisional_score"] = item.get("score")
            item.update(correct=None, score=None, pending=True,
                        note="静态分析或历史估分未经完整验证，仅供审阅，待复核")
        elif not _confirmed(item):
            item.update(correct=None, score=None, pending=True)
    graded = [it for it in result["items"] if it.get("graded")]
    result["score"] = {**(result.get("score") or {}), **_score_summary(graded)}
    for section in result.get("by_section") or []:
        nos = section.get("question_nos")
        sub = [it for it in graded if it["no"] in nos] if nos is not None else [
            it for it in graded if it.get("type") == section.get("type")]
        section.update(_score_summary(sub))
    result["kp_summary"], result["weak_kps"] = _kp_summary(graded)
    result["pending_nos"] = [it["no"] for it in graded if not _confirmed(it)]
    result["pending_kps"] = _pending_kps(graded)
    if result["pending_nos"]:
        note = "待复核题不计入正式总分、班级均分或知识点掌握度；历史原始数据未修改。"
        result["notes"] = list(result.get("notes") or [])
        if note not in result["notes"]:
            result["notes"].append(note)
    return result


def load_results(paper_id: str, student_id: Optional[str] = None) -> List[Dict]:
    path = os.path.join(RESULTS_DIR, f"{paper_id}.jsonl")
    if not os.path.exists(path):
        return []
    rows = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            if student_id is None or str(r.get("student_id")) == str(student_id):
                rows.append(_read_result(r))
    return rows


def latest_result(paper_id: str, student_id: str) -> Optional[Dict]:
    rows = load_results(paper_id, student_id)
    return rows[-1] if rows else None


if __name__ == "__main__":                              # 自检
    ps = list_papers()
    print("试卷数:", len(ps))
    for p in ps:
        print(" ", p["paper_id"], p["title"], f'{p["complete_count"]}/{p["question_count"]}',
              "KP", p["kp_count"])
    p = load_paper("hnp_c_final")
    v = paper_view("hnp_c_final")
    leak = [q["no"] for q in v["questions"] if "answer" in q or "reference_code" in q]
    print("题面泄题字段:", leak or "无 ✓")
    # 构造一份作答：选择全按正确答案、填空按答案、编程给参考代码
    ans = {}
    for q in p["questions"]:
        if not q["complete"]:
            continue
        if q["type"] == "choice":
            ans[str(q["no"])] = q["answer"]
        elif q["type"] == "fill":
            ans[str(q["no"])] = [g[0] for g in q["answer_groups"]]
        else:
            ans[str(q["no"])] = q["reference_code"]
    r = grade("hnp_c_final", ans, student_id="__selftest__")
    obj_full = obj_got = 0.0
    for it in r["items"]:
        if it["graded"] and it["type"] != "programming":
            obj_full += it["max"]
            obj_got += it["score"]
    print("按标准答案作答 —— 客观题 %s/%s" % (round(obj_got, 4), round(obj_full, 4)))
    for it in r["items"]:
        if it["graded"] and it["type"] == "programming":
            print("   编程题 %d: %s/%s  %s" % (it["no"], it["score"], it["max"],
                                               (it.get("note") or "")[:40]))
    print("跳过残缺 %d 题，待人工 %s" % (len(r["skipped"]), r["pending_nos"] or "无"))
    print("kp 聚合 %d 个知识点，薄弱 %d 个" % (len(r["kp_summary"]), len(r["weak_kps"])))

    # 关键不变量：① 题面不得泄题；② 客观题按答案作答必须拿满分；
    # ③ 编程静态证据不能冒充正式成绩。
    assert not leak, "题面泄漏了答案/参考代码"
    assert abs(obj_got - obj_full) < 1e-6, "客观题按标准答案作答应拿满分"
    prog = [it for it in r["items"] if it["graded"] and it["type"] == "programming"]
    assert all(it["score"] is None and it["pending"] for it in prog), "静态证据应待复核"
    # 残缺题不得计入总分（否则把「题面缺失」当成「学生不会」）
    assert all(it["max"] == 0 for it in r["items"] if not it["complete"]), "残缺题不得计入分母"
    print("自检通过 ✓（未写盘）")
