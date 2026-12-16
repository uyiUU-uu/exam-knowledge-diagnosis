"""非判分的作答核对：只用参考答案与确定性规则，不做生成式判断。"""
import copy

from grading.objective_grader import grade_objective

UNCERTAIN = {"verdict": "uncertain", "reason": "缺少可靠判断依据，请补充题目条件或请教师核对。",
             "correction": "", "reference_origin": "missing"}


def check_answer(question, answer):
    """比对参考答案给出对错；无法确定性判断时明确返回 uncertain，不猜错。"""
    if "[?]" in str(answer) or "[?]" in question.get("stem", ""):
        return {**UNCERTAIN, "reason": "题干或作答仍有无法辨认的字符，请先核对原卷。"}
    reference = question.get("reference_answer") or question.get("answer")
    if reference and question.get("type") in {"single_choice", "multi_choice", "judge", "fill", "choice"}:
        grade = grade_objective({**question, "answer": reference}, answer)
        if not grade.needs_review and grade.correct in (0, 1):
            return {"verdict": "correct" if grade.correct else "incorrect", "reason": grade.detail,
                    "correction": str(reference), "reference_origin": "provided"}
    if question.get("type") in {"programming", "short_answer"}:
        return {**UNCERTAIN,
                "reason": "编程题与简答题需按评分细则人工核对，系统只保留作答与参考答案供对照。",
                "correction": str(reference or "")}
    return {**UNCERTAIN, "reason": "未提供可核对的参考答案，请教师按原卷标准答案核对。",
            "correction": str(reference or "")}


def check_submission(student_id, questions, answers):
    snapshots, rows, pending = {}, [], []
    for qid, question in questions.items():
        check = check_answer(question, answers.get(qid, ""))
        snapshots[qid] = {**copy.deepcopy(question), "checking": check, "assessment_mode": "correctness"}
        unknown = check["verdict"] == "uncertain"
        rows.append({"question_id": qid, "given": answers.get(qid, ""), "expected": question.get("answer"),
                     "correct": {"correct": 1, "incorrect": 0}.get(check["verdict"]),
                     "score": None, "max_score": None, "needs_review": unknown, "detail": check["reason"]})
        if unknown:
            pending.append({"question_id": qid, "reason": check["reason"], "answer": answers.get(qid, "")})
    return {"student_id": student_id, "question_snapshots": snapshots, "submitted_answers": answers,
            "objective": {"results": rows, "summary": {}}, "programming": [], "short_answer": [],
            "needs_review": pending, "kp_mastery": {}, "mastery_by_question": {}, "answer_records": []}
