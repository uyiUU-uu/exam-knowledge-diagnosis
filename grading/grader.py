"""
自动批改统一入口（方案阶段二、三、五的编排层）
================================
把一份学生作答（question_id -> answer）编排为完整判分报告：

    原始作答 → answer_parser 解析 → 内容安全扫描(sanitizer) → 卷面体检(screener)
        → 按题型分发
        ├─ 客观题  → objective_grader（确定性，100%）
        ├─ 编程题  → code_analyzer 静态分析 + LLM 语义判分（若已配置且通过安全扫描）
        └─ 简答题  → LLM 语义判分（若已配置且通过安全扫描），未配置则降级待人工
    → 汇总 + AnswerRecord（对接认知诊断）+ 知识点掌握度
    → 待人工项入复核队列（review_queue，供教师裁决与回流）

LLM 未配置时系统仍可运行：客观题/编程题静态维度正常判分，
LLM 维度与简答题标记为「待人工/待接入」，保证可分期上线。

内容安全：高风险作答（危险代码 / 提示注入）不送 LLM 语义判分，直接转人工，
避免评分被污染；学生代码只可在已启用的隔离沙箱中执行，不在宿主机执行。
"""

import copy
from typing import List, Dict, Optional, Any, Callable

from data import exam_bank
from . import code_analyzer, dimension_mapper, review_queue
from .answer_parser import parse_submission, Submission
from .objective_grader import (
    grade_objective, summarize as objective_summarize, OBJECTIVE_TYPES, GradeResult,
)
from .rubric import dimensions_for, TYPE_PROGRAMMING, TYPE_SHORT_ANSWER
from .llm_client import LLMClient
from .sanitizer import scan_submission
from .screener import screen_items
from .dimension_mapper import (
    KPMastery, dims_to_kp_mastery, merge_kp_mastery,
    objective_record, programming_record, short_answer_record, programming_overall,
    weighted_average, valid_score, scoring_completeness,
)

TYPE_PROGRAMMING_Q = "programming"
TYPE_SHORT_ANSWER_Q = "short_answer"


def default_lookup(qid: str) -> Optional[Dict]:
    """统一题目查找：先扩充题库，再既有单选题库"""
    q = exam_bank.get_exam_question_by_id(qid)
    if q is not None:
        return q
    try:
        from utils.question_bank import get_question_by_id
        return get_question_by_id(qid)
    except Exception:
        return None


class Grader:
    def __init__(self, llm_client: Optional[LLMClient] = None,
                 lookup: Optional[Callable[[str], Optional[Dict]]] = None, review_backend=None):
        self.llm = llm_client if llm_client is not None else LLMClient.from_env()
        self.lookup = lookup or default_lookup
        self.review_backend = review_backend or review_queue

    # ---------- 编程题 ----------
    def _grade_programming(self, student_id: str, q: Dict, code: str,
                           allow_llm_scoring: bool = True) -> Dict:
        # 未作答（空白源码）先短路：否则静态分析会沿用它自己的中性默认值
        # （D003 逻辑正确性按 0.5、其余维度按 0.6 兜底），让一份空卷拿到约 0.35 分。
        # 这是凭空送分，且会经 kp_mastery 污染掌握度诊断；与客观题空白一致转人工。
        if not (code or "").strip():
            return {
                "question_id": q["id"], "type": q["type"], "kp_id": q.get("kp_id"),
                "overall": None, "dimensions": {}, "summary": {"scored_dims": 0},
                "record": None, "kp_mastery": {}, "pending": True,
                "note": "未作答（空白源码），转人工复核",
                "provisional_overall": None,
                "scoring_status": scoring_completeness({}, dimensions_for(TYPE_PROGRAMMING), ("D003",)),
            }

        dim_scores = code_analyzer.analyze_code(code, q, include_dynamic=True, include_llm=True)
        required_dims = dimensions_for(TYPE_PROGRAMMING)
        invalid_dims = _normalize_dimensions(dim_scores, required_dims)
        # 沙箱动态测试是逻辑正确性的最高优先级证据；不可用时保持原有近似策略。
        from .code_runner import judge
        runner = judge(code, q.get("test_cases") or [])
        sandbox_summary = {
            # executed 只代表本次确实在隔离容器中运行过，不能与“配置允许沙箱”混淆。
            "executed": runner.get("executed", False),
            "enabled": runner.get("executed", False),  # 兼容已有前端字段
            "passed": runner.get("passed"),
            "total_cases": len(runner.get("cases") or []),
            "passed_cases": sum(1 for item in (runner.get("cases") or []) if item.get("passed")),
            "reason": runner.get("reason", ""),
            "failure_types": sorted({item.get("failure_type") for item in (runner.get("cases") or []) if item.get("failure_type")}),
            # 仅公开用例序号和结果；绝不泄露隐藏用例的输入、期望输出或实际输出。
            "case_results": [
                {"number": index + 1, "passed": item.get("passed"),
                 "failure_type": item.get("failure_type")}
                for index, item in enumerate(runner.get("cases") or [])
            ],
            "compile_stderr": runner.get("compile_stderr", ""),
        }
        cases = runner.get("cases") or []
        sandbox_logic_verified = bool(runner.get("executed") and cases
                                      and all(isinstance(item.get("passed"), bool) for item in cases))
        if sandbox_logic_verified and "D003" in dim_scores:
            cases = runner.get("cases") or []
            score = sum(1 for item in cases if item["passed"]) / len(cases) if cases else 0.0
            logical = dim_scores["D003"]
            logical.score = score
            logical.method = "sandbox"
            logical.approximated = False
            logical.note = f"沙箱隐藏测试：{sum(1 for item in cases if item['passed'])}/{len(cases)} 通过"
            logical.issues = [] if runner.get("passed") else ["未通过全部隐藏测试用例"]

        # LLM 语义判分填充开放维度
        # LLM 可用时，把「开放维度(llm) + 动态维度(dynamic)」一并交给 LLM 语义判分，
        # 使逻辑正确性等核心维度得到语义评分证据（替代静态启发式近似）
        # 安全策略：高风险作答（危险代码/提示注入）不送 LLM，仅保留静态分析结果
        llm_dims = [d for d in required_dims if d.detect in ("llm", "dynamic")
                    or dim_scores[d.id].score is None]
        if allow_llm_scoring and self.llm.is_available() and llm_dims:
            try:
                llm_out = self.llm.score_dimensions(q, code, llm_dims)
            except Exception:
                llm_out = None
            for dim_id, v in _validated_llm_output(llm_out, llm_dims).items():
                # 动态沙箱已有逻辑正确性证据时，LLM 不得覆盖该结果。
                if dim_id == "D003" and sandbox_logic_verified:
                    continue
                if dim_id in dim_scores:
                    dim_scores[dim_id].score = v["score"]
                    dim_scores[dim_id].method = "llm"
                    dim_scores[dim_id].approximated = False
                    dim_scores[dim_id].note = v.get("reason", "")
                    if v.get("invalid"):
                        invalid_dims.add(dim_id)

        status = scoring_completeness(dim_scores, required_dims, ("D003",))
        status["invalid_dimensions"] = sorted(set(status["invalid_dimensions"]) | invalid_dims)
        status["complete"] = status["complete"] and not invalid_dims
        # 已评分维度保留为临时证据；完整量规和核心逻辑证据齐备后才生成正式成绩。
        provisional = programming_overall(dim_scores)
        overall = provisional if status["complete"] and allow_llm_scoring else None
        summary = code_analyzer.summarize_programming(dim_scores)
        summary["overall"] = overall
        record = programming_record(student_id, q, dim_scores) if overall is not None else None
        kp_m = dims_to_kp_mastery(dim_scores, q.get("kp_id"), dimension_mapper.collect_question_kps(q)) if record is not None else {}
        return {
            "question_id": q["id"], "type": q["type"], "kp_id": q.get("kp_id"),
            "overall": round(overall, 4) if overall is not None else None,
            "dimensions": {k: _dim_to_dict(v) for k, v in dim_scores.items()},
            "summary": summary, "record": record, "kp_mastery": kp_m,
            "sandbox": sandbox_summary,
            "provisional_overall": round(provisional, 4) if provisional is not None else None,
            "scoring_status": status,
            "pending": overall is None,
            "note": (None if overall is not None else _completion_note(status)
                     if allow_llm_scoring else "作答触发内容安全策略，保留静态证据并转人工复核"),
        }

    # ---------- 简答题 ----------
    def _grade_short_answer(self, student_id: str, q: Dict, answer: str,
                            allow_llm_scoring: bool = True) -> Dict:
        sa_dims = dimensions_for(TYPE_SHORT_ANSWER)
        if not (answer or "").strip():
            return {
                "question_id": q["id"], "type": q["type"], "kp_id": q.get("kp_id"),
                "overall": None, "dimensions": {}, "pending": True,
                "note": "未作答（空白答案），转人工复核", "record": None, "kp_mastery": {},
                "provisional_overall": None, "scoring_status": scoring_completeness({}, sa_dims),
            }
        if not allow_llm_scoring:
            return {
                "question_id": q["id"], "type": q["type"], "kp_id": q.get("kp_id"),
                "overall": None, "dimensions": {}, "pending": True,
                "note": "作答触发内容安全策略（高风险），不送 LLM 语义判分，转人工复核",
                "record": None, "kp_mastery": {},
                "provisional_overall": None, "scoring_status": scoring_completeness({}, sa_dims),
            }
        if not self.llm.is_available():
            return {
                "question_id": q["id"], "type": q["type"], "kp_id": q.get("kp_id"),
                "overall": None, "dimensions": {}, "pending": True,
                "note": "简答题需 LLM 语义判分，当前未配置 API Key，待人工/待接入",
                "record": None, "kp_mastery": {},
                "provisional_overall": None, "scoring_status": scoring_completeness({}, sa_dims),
            }
        try:
            llm_out = self.llm.score_short_answer(q, answer, sa_dims)
        except Exception:
            llm_out = None
        llm_out = _validated_llm_output(llm_out, sa_dims)
        dim_scores = {}
        invalid_dims = set()
        for d in sa_dims:
            v = llm_out.get(d.id)
            score = v["score"] if v else None
            if v and v.get("invalid"):
                invalid_dims.add(d.id)
            dim_scores[d.id] = code_analyzer.DimensionScore(
                d.id, d.name, d.kp_ids, score, 1.0, "llm", weight=d.weight,
                note=v.get("reason", "") if v else "LLM 未返回该维度")
        status = scoring_completeness(dim_scores, sa_dims)
        status["invalid_dimensions"] = sorted(set(status["invalid_dimensions"]) | invalid_dims)
        status["complete"] = status["complete"] and not invalid_dims
        provisional = weighted_average(dim_scores)
        # 原有线性抬分没有独立人工样本依据，正式得分直接使用量规加权平均。
        overall = provisional if status["complete"] else None
        record = short_answer_record(student_id, q, overall, dim_scores=dim_scores) if overall is not None else None
        kp_m = dims_to_kp_mastery(dim_scores, q.get("kp_id"), dimension_mapper.collect_question_kps(q)) if record is not None else {}
        return {
            "question_id": q["id"], "type": q["type"], "kp_id": q.get("kp_id"),
            "overall": round(overall, 4) if overall is not None else None,
            "dimensions": {k: _dim_to_dict(v) for k, v in dim_scores.items()},
            "provisional_overall": round(provisional, 4) if provisional is not None else None,
            "scoring_status": status,
            # LLM 返回为空/异常时不再静默算 14 分，标记为待人工
            "pending": overall is None, "record": record, "kp_mastery": kp_m,
            "note": None if overall is not None else _completion_note(status),
        }

    # ---------- 主入口 ----------
    def grade_submission(self, student_id: str, answers: Dict[str, Any],
                         enqueue_review: bool = False,
                         session_id: Optional[str] = None) -> Dict:
        """
        编排一次完整批改。
        enqueue_review=True 时把待人工项写入复核队列（由 API 层开启，默认关闭以保持函数纯净）。
        """
        sub: Submission = parse_submission(student_id, answers, self.lookup)

        objective_results: List[GradeResult] = []
        programming_results: List[Dict] = []
        short_answer_results: List[Dict] = []
        answer_records: List[Dict] = []
        kp_mastery: Dict[int, KPMastery] = {}
        mastery_by_question: Dict[str, Dict] = {}
        question_snapshots: Dict[str, Dict] = {}
        needs_review: List[Dict] = []

        # 内容安全扫描（危险代码 / 提示注入 / 异常字符）—— 仅标记，不阻断
        scan_inputs = []
        for it in sub.items:
            q = self.lookup(it.question_id)
            scan_inputs.append({"question_id": it.question_id,
                                "qtype": (q or {}).get("type", ""),
                                "answer": it.answer})
        security = scan_submission(scan_inputs)
        risk_by_q = {f["question_id"]: f for f in security.get("flagged", [])}

        # 卷面体检（空白率 / 无意义作答 / 异常长度 / 题号缺失）
        screening = screen_items([
            {"question_id": it.question_id, "qtype": it.qtype,
             "answer": it.answer, "found": it.found} for it in sub.items])

        for item in sub.items:
            q = self.lookup(item.question_id)
            sec = risk_by_q.get(item.question_id)
            high_risk = bool(sec and sec.get("risk_level") == "high")

            if q is None:
                needs_review.append(_review_entry(item.question_id, "", "题目不存在",
                                                  item.answer))
                continue
            qtype = q.get("type", "")
            question_snapshots[item.question_id] = copy.deepcopy(q)

            if qtype in OBJECTIVE_TYPES:
                res = grade_objective(q, item.answer, max_score=float(q.get("score", 1.0)))
                objective_results.append(res)
                if res.needs_review:
                    needs_review.append(_review_entry(item.question_id, qtype, res.detail,
                                                      item.answer, res.score))
                elif high_risk:
                    needs_review.append(_review_entry(
                        item.question_id, qtype, _sec_reason(sec), item.answer, res.score))
                else:
                    record = objective_record(student_id, q, res)
                    if record is not None:
                        answer_records.append(record)
                    evidence = {kp: KPMastery(kp, float(res.correct), 1.0,
                                              [f"OBJ:{item.question_id}"])
                                for kp in dimension_mapper.collect_question_kps(q)}
                    mastery_by_question[item.question_id] = {str(kp): m.to_dict() for kp, m in evidence.items()}
                    merge_kp_mastery(kp_mastery, evidence)

            elif qtype == TYPE_PROGRAMMING_Q:
                r = self._grade_programming(student_id, q, item.answer or "",
                                            allow_llm_scoring=not high_risk)
                r["max_score"] = float(q.get("score", 1.0))
                programming_results.append(r)
                if high_risk:
                    needs_review.append(_review_entry(item.question_id, qtype,
                                                      _sec_reason(sec), item.answer, r.get("overall")))
                elif r.get("pending"):
                    # 未判分（静态分析与 LLM 都没给出有效维度）必须进复核队列：
                    # 否则该题既不计分、又不在待办里，等于从卷面上凭空消失
                    # （简答分支已有同样处理，此前编程分支漏了）。
                    needs_review.append(_review_entry(item.question_id, qtype,
                                                      r.get("note") or "未获得有效维度评分",
                                                      item.answer, r.get("overall")))
                else:
                    if r["record"]:
                        answer_records.append(r["record"])
                    mastery_by_question[item.question_id] = {str(kp): m.to_dict() for kp, m in r["kp_mastery"].items()}
                    merge_kp_mastery(kp_mastery, r["kp_mastery"])

            elif qtype == TYPE_SHORT_ANSWER_Q:
                r = self._grade_short_answer(student_id, q, item.answer or "",
                                             allow_llm_scoring=not high_risk)
                r["max_score"] = float(q.get("score", 1.0))
                short_answer_results.append(r)
                if r.get("pending"):
                    needs_review.append(_review_entry(item.question_id, qtype, r["note"],
                                                      item.answer, r.get("overall")))
                else:
                    if r["record"]:
                        answer_records.append(r["record"])
                    mastery_by_question[item.question_id] = {str(kp): m.to_dict() for kp, m in r["kp_mastery"].items()}
                    merge_kp_mastery(kp_mastery, r["kp_mastery"])
            else:
                needs_review.append(_review_entry(item.question_id, qtype,
                                                  f"未支持的题型 {qtype}", item.answer))

        # 待人工项入复核队列（教师可逐题裁决并一键回流）
        enqueued = 0
        if enqueue_review and needs_review:
            try:
                enqueued = self.review_backend.enqueue(student_id, needs_review, session_id=session_id)
            except Exception:
                enqueued = 0

        return {
            "student_id": str(student_id),
            "llm_available": self.llm.is_available(),
            "objective": {
                "summary": objective_summarize(objective_results),
                "results": [_grade_result_to_dict(r) for r in objective_results],
            },
            "programming": programming_results,
            "short_answer": short_answer_results,
            "answer_records": answer_records,
            "question_snapshots": question_snapshots,
            "mastery_by_question": mastery_by_question,
            "kp_mastery": {str(kp): m.to_dict() for kp, m in sorted(kp_mastery.items())},
            "needs_review": needs_review,
            "enqueued_reviews": enqueued,
            "security": security,
            "screening": screening,
            "summary": _overall_summary(objective_results, programming_results, short_answer_results),
        }


# ==================== 序列化辅助 ====================

def _validated_llm_output(output, dimensions) -> Dict:
    """即使替换 LLM 客户端，也不能绕过评分格式和范围校验。"""
    if not isinstance(output, dict):
        return {}
    result = {}
    for dim in dimensions:
        if dim.id not in output:
            continue
        item = output[dim.id]
        if (not isinstance(item, dict) or not valid_score(item.get("score"))
                or not isinstance(item.get("reason", ""), str)):
            result[dim.id] = {"score": None, "reason": "该维度评分格式非法或分数不在 0~1 范围，待人工复核", "invalid": True}
        else:
            result[dim.id] = {"score": float(item["score"]), "reason": item.get("reason", "")}
    return result


def _normalize_dimensions(dim_scores: Dict, dimensions) -> set:
    invalid = set()
    for dim in dimensions:
        ds = dim_scores.get(dim.id)
        if ds is None:
            dim_scores[dim.id] = code_analyzer.DimensionScore(
                dim.id, dim.name, dim.kp_ids, None, 1.0, dim.detect, weight=dim.weight,
                note="未返回该量规维度，待人工复核")
        elif ds.score is not None and not valid_score(ds.score):
            invalid.add(dim.id)
            ds.score = None
            ds.note = "该维度评分非法或超出 0~1 范围，待人工复核"
        elif ds.note == "default":
            # 自定义量规尚无检测器时，分析器的中性占位值不能算评分覆盖。
            ds.score = None
            ds.approximated = True
            ds.note = "该维度没有专用检测器，未判分，待人工复核"
        # 采用量规权重，拒绝外部结果修改权重来绕过覆盖率门槛。
        dim_scores[dim.id].weight = dim.weight
    return invalid


def _completion_note(status: Dict) -> str:
    reasons = []
    if status.get("missing_dimensions"):
        reasons.append("量规维度未全部判分：" + ", ".join(status["missing_dimensions"]))
    if status.get("invalid_dimensions"):
        reasons.append("评分格式或范围非法：" + ", ".join(status["invalid_dimensions"]))
    if status.get("unverified_core_dimensions"):
        reasons.append("核心逻辑只有静态近似，需沙箱、LLM 或人工核查：" + ", ".join(status["unverified_core_dimensions"]))
    return "；".join(reasons or ["未获得足够的有效评分证据"]) + "；已判维度保留，转人工复核"

def _review_entry(question_id: str, qtype: str, reason: str, answer: Any,
                  auto_score: Optional[float] = None) -> Dict:
    """构造一条待人工复核项（含复核队列所需上下文）"""
    ans = answer if isinstance(answer, str) else ("" if answer is None else str(answer))
    return {
        "question_id": question_id,
        "qtype": qtype,
        "reason": reason,
        "answer": ans,
        "auto_score": auto_score,
    }


def _sec_reason(sec: Optional[Dict]) -> str:
    """由安全扫描结果生成转人工原因文案"""
    if not sec:
        return "触发内容安全策略，转人工复核"
    flags = sec.get("flags") or []
    desc = flags[0].get("desc") if flags else "高风险作答"
    return f"触发内容安全策略（{desc}），不自动判分，转人工复核"


def _dim_to_dict(ds) -> Dict:
    return {
        "dim_id": ds.dim_id, "name": ds.name, "kp_ids": ds.kp_ids,
        "score": ds.score, "method": ds.method, "weight": ds.weight,
        "approximated": ds.approximated, "issues": ds.issues, "note": ds.note,
    }


def _grade_result_to_dict(r: GradeResult) -> Dict:
    return {
        "question_id": r.question_id, "qtype": r.qtype, "correct": r.correct,
        "score": r.score, "max_score": r.max_score, "confidence": r.confidence,
        "needs_review": r.needs_review, "expected": r.expected,
        "given": r.given, "detail": r.detail,
    }


def _overall_summary(obj: List[GradeResult], prog: List[Dict], sa: List[Dict]) -> Dict:
    obj_scored = [r for r in obj if r.correct is not None]
    obj_acc = (sum(1 for r in obj_scored if r.correct == 1) / len(obj_scored)) if obj_scored else None
    prog_scores = [p["overall"] for p in prog if p.get("overall") is not None]
    sa_scores = [s["overall"] for s in sa if s.get("overall") is not None]
    return {
        "objective_count": len(obj),
        "objective_accuracy": round(obj_acc, 4) if obj_acc is not None else None,
        "programming_count": len(prog),
        "programming_avg": round(sum(prog_scores) / len(prog_scores), 4) if prog_scores else None,
        "short_answer_count": len(sa),
        "short_answer_avg": round(sum(sa_scores) / len(sa_scores), 4) if sa_scores else None,
    }


# 便捷函数
def grade(student_id: str, answers: Dict[str, Any],
          llm_client: Optional[LLMClient] = None) -> Dict:
    return Grader(llm_client=llm_client).grade_submission(student_id, answers)
