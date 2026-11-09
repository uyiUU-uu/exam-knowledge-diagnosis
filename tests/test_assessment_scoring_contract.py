"""Synthetic regressions for confirmed grades versus evidence awaiting review."""
import asyncio
import copy
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from grading.objective_grader import grade_fill, grade_objective
from tutor import exercise
from utils import paper_bank


def paper_fixture(monkeypatch, questions):
    rows = [{"no": n + 1, "complete": True, "score": 10, "kp_id": n + 1,
             "kp_name": f"synthetic kp {n + 1}", "chapter": "synthetic", "stem": "synthetic",
             **q} for n, q in enumerate(questions)]
    paper = {"paper_id": "synthetic", "title": "synthetic paper", "questions": rows,
             "stated_total_score": sum(q["score"] for q in rows),
             "sections": [{"title": kind, "type": kind,
                            "question_nos": [q["no"] for q in rows if q["type"] == kind]}
                           for kind in dict.fromkeys(q["type"] for q in rows)]}
    monkeypatch.setattr(paper_bank, "load_paper", lambda _: copy.deepcopy(paper))
    return paper


@pytest.mark.parametrize("expected,given,correct", [
    ("printf", "PRINTF", 0), ("value", "Value", 0),
    ('"a b"', '"ab"', 0), ('"a  b"', '"a b"', 0),
    ("'a'", "'A'", 0), ("float double", "floatdouble", 0),
    ("printf scanf", "PRINTF SCANF", 0), ("count total", "Count total", 0),
    ("x + + y", "x++y", 0), ("x<z||y<z", "x < z || y < z", 1),
    ("float double", "float   double", 1), ('"a b"', ' "a b" ', 1),
])
def test_c_fill_preserves_semantic_tokens(expected, given, correct):
    q = {"id": "synthetic", "type": "fill", "answer": expected}
    result = grade_objective(q, given)
    assert result.correct == correct and not result.needs_review
    assert result.score == correct


@pytest.mark.parametrize("given", ["88", "0x58", "0130", "88.0", "８８"])
def test_numeric_equivalents_remain_accepted(given):
    assert grade_fill({"answer": "88", "equivalents": ["0x58", "0130"]}, given).correct == 1


def test_natural_text_and_explicit_equivalents_remain_accepted():
    assert grade_fill({"answer": "Pointer arithmetic", "answer_format": "text"},
                      " POINTER   ARITHMETIC ").correct == 1
    assert grade_fill({"answer": "float double", "equivalents": ["float,double", "float、double"]},
                      "float、double").correct == 1
    assert grade_fill({"answer": "指针"}, " 指针 ").correct == 1


@pytest.mark.parametrize("metadata", [{"answer_format": "output"}, {"stem": "程序输出结果是____"}])
def test_output_keeps_internal_spaces_and_case(metadata):
    q = {"answer": "Hello  world", **metadata}
    assert grade_fill(q, "Hello world").correct == 0
    assert grade_fill(q, "hello  world").correct == 0
    assert grade_fill(q, "Hello  world").correct == 1


@pytest.mark.parametrize("given", ["A/B", "AB", "A or B"])
def test_paper_single_choice_ambiguity_cannot_be_truncated(monkeypatch, given):
    paper_fixture(monkeypatch, [{"type": "choice", "answer": "A"}])
    result = paper_bank.grade("synthetic", {"1": given})
    item = result["items"][0]
    assert item["pending"] and item["correct"] is None and item["score"] is None
    assert result["score"]["got"] is None and result["score"]["judged_full"] == 0
    assert result["kp_summary"] == result["weak_kps"] == []


def test_paper_fill_uses_same_c_and_numeric_rules(monkeypatch):
    paper_fixture(monkeypatch, [{"type": "fill", "answer_groups": [["printf"], ['"a b"'], ["88", "0x58"]]}])
    result = paper_bank.grade("synthetic", {"1": ["PRINTF", '"ab"', "0130"]})
    item = result["items"][0]
    assert [b["correct"] for b in item["blanks"]] == [False, False, True]
    assert not item["pending"] and item["score"] == 3.3333


def test_paper_fill_missing_key_or_ambiguous_blank_is_pending(monkeypatch):
    paper_fixture(monkeypatch, [{"type": "fill", "answer_groups": [["printf"], ["int"]]},
                               {"type": "fill", "answer_groups": []}])
    result = paper_bank.grade("synthetic", {"1": ["printf", ""], "2": ["anything"]})
    assert result["pending_nos"] == [1, 2]
    assert result["score"]["got"] is None and result["kp_summary"] == []
    assert result["items"][0]["blanks"][0]["correct"] is True


@pytest.mark.parametrize("code", ["int main(void){return 0;}", "def main(): return 0", "", "   "])
def test_static_programming_evidence_is_never_a_formal_grade(monkeypatch, code):
    paper_fixture(monkeypatch, [{"type": "choice", "answer": "A"},
                               {"type": "programming", "score": 20,
                                "stem": "Read ten integers and print their sorted values."}])
    result = paper_bank.grade("synthetic", {"1": "A", "2": code})
    item = result["items"][1]
    assert item["pending"] and item["score"] is None and item["correct"] is None
    assert not item["scoring_status"]["complete"]
    assert result["score"] == {"got": None, "full": 30.0, "accuracy": None,
                               "judged_got": 10.0, "judged_full": 10.0,
                               "judged_accuracy": 1.0, "judged_count": 1, "pending_count": 1,
                               "stated_total_score": 30}
    assert result["pending_nos"] == [2]
    assert [kp["kp_id"] for kp in result["kp_summary"]] == [1]
    assert [kp["kp_id"] for kp in result["pending_kps"]] == [2]
    assert result["weak_kps"] == []
    assert result["by_section"][1]["got"] is None
    if code.strip():
        assert item["provisional_score"] is not None and item["dimensions"]
        assert item["dimensions"]["D003"]["approximated"]


def test_static_analyzer_failure_remains_pending(monkeypatch):
    from grading import code_analyzer
    paper_fixture(monkeypatch, [{"type": "programming"}])
    def fail(*args, **kwargs):
        assert kwargs["include_llm"] is False
        raise RuntimeError("synthetic analyzer unavailable")
    monkeypatch.setattr(code_analyzer, "analyze_code", fail)
    item = paper_bank.grade("synthetic", {"1": "int main(){return 0;}"})["items"][0]
    assert item["pending"] and item["score"] is None and item["provisional_score"] is None


def test_confirmed_objective_only_paper_still_has_formal_total(monkeypatch):
    paper_fixture(monkeypatch, [{"type": "choice", "answer": "A"},
                               {"type": "fill", "answer_groups": [["88"]]},
                               {"type": "programming", "complete": False}])
    result = paper_bank.grade("synthetic", {"1": "a", "2": ["0x58"]})
    assert result["score"]["got"] == result["score"]["full"] == 20
    assert result["score"]["accuracy"] == 1 and result["pending_nos"] == []
    assert result["items"][2]["max"] == 0 and not result["items"][2]["graded"]


def legacy_result():
    return {"paper_id": "synthetic", "student_id": "synthetic", "score": {"got": 15.496, "full": 20},
            "items": [{"no": 1, "type": "programming", "graded": True, "complete": True,
                       "score": 15.496, "max": 20, "correct": True, "pending": False,
                       "kp_id": 1, "dimensions": {"D003": {"score": 0.7}}}],
            "by_section": [{"title": "programming", "type": "programming", "got": 15.496, "full": 20}],
            "kp_summary": [{"kp_id": 1, "mastery": .7748}], "weak_kps": [], "pending_nos": []}


def test_legacy_static_estimate_read_does_not_rewrite_history(tmp_path, monkeypatch):
    monkeypatch.setattr(paper_bank, "RESULTS_DIR", str(tmp_path))
    original = legacy_result()
    path = tmp_path / "synthetic.jsonl"
    path.write_text(json.dumps(original) + "\n", encoding="utf-8")
    before = path.read_bytes()
    result = paper_bank.latest_result("synthetic", "synthetic")
    assert path.read_bytes() == before
    assert original["items"][0]["score"] == 15.496
    assert result["items"][0]["provisional_score"] == 15.496
    assert result["items"][0]["score"] is None and result["pending_nos"] == [1]
    assert result["score"]["got"] is None and result["by_section"][0]["got"] is None
    assert result["kp_summary"] == [] and result["weak_kps"] == []


def test_history_complete_flag_alone_is_not_scoring_evidence():
    from grading.rubric import dimensions_for, TYPE_PROGRAMMING
    result = legacy_result()
    item = result["items"][0]
    item["scoring_status"] = {"complete": True}
    item["dimensions"] = {d.id: {"score": .8, "weight": d.weight, "method": "manual", "approximated": False}
                          for d in dimensions_for(TYPE_PROGRAMMING)}
    assert paper_bank._read_result(result)["score"]["got"] == 15.496
    item["dimensions"]["D003"]["method"] = "static"
    assert paper_bank._read_result(result)["score"]["got"] is None


@pytest.mark.parametrize("qtype,given", [("programming", "int main(){return 0;}"),
                                          ("short_answer", "a paraphrased definition"),
                                          ("short_answer", "trusted reference"), ("unknown", "anything")])
def test_subjective_practice_is_pending_and_reads_reference_answer(qtype, given):
    result = exercise.check_answer({"id": "synthetic", "type": qtype,
                                    "reference_answer": "trusted reference", "analysis": "synthetic explanation"}, given)
    assert result["correct"] is None and result["score"] is None
    assert result["pending"] and result["needs_review"]
    assert any("trusted reference" in step for step in result["feedback_steps"])
    assert not any("回答正确" in step for step in result["feedback_steps"])


def test_generic_open_answer_placeholder_is_not_a_correct_answer():
    result = exercise.check_answer({"id": "generic_999", "type": "short_answer",
                                    "answer": "（开放题，言之有理即可）"}, "（开放题，言之有理即可）")
    assert result["correct"] is None and result["score"] is None and result["pending"]
    assert not any("参考答案" in step for step in result["feedback_steps"])


@pytest.mark.parametrize("kind", ["choice", "single_choice", "multi_choice"])
def test_practice_choice_aliases_use_deterministic_grader(kind):
    result = exercise.check_answer({"id": "synthetic", "type": kind, "answer": "A"}, "a")
    assert result["correct"] == 1 and result["score"] == 1 and not result["pending"]


def test_practice_rule_failure_does_not_guess_exact_match(monkeypatch):
    def fail(*args, **kwargs):
        raise ValueError("synthetic failure")
    monkeypatch.setattr(exercise, "grade_objective", fail)
    result = exercise.check_answer({"type": "judge", "answer": "对"}, "对")
    assert result["correct"] is None and result["score"] is None and result["pending"]


def practice_call(monkeypatch, question, given="anything", exercise_id="synthetic"):
    from api.routers import tutor
    from data import exam_bank
    records = []
    fake_tracker = SimpleNamespace(add_practice=lambda **kwargs: records.append(kwargs))
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(tracker=fake_tracker)))
    monkeypatch.setattr(tutor, "_identity", lambda _: {"sub": "synthetic", "role": "demo"})
    monkeypatch.setattr(tutor, "require_student_or_teacher", lambda *args: None)
    monkeypatch.setattr(tutor, "_stat_exercise", lambda correct: None)
    monkeypatch.setattr(exam_bank, "get_exam_question_by_id", lambda _: question)
    req = tutor.PracticeCheckReq(exercise_id=exercise_id, student_input=given, student_id="901")
    result = asyncio.run(tutor.tutor_practice_check(req, request))
    return result, records


@pytest.mark.parametrize("given", ["trusted reference", "a paraphrase", "nonsense"])
def test_subjective_practice_api_does_not_pollute_diagnosis(monkeypatch, given):
    result, records = practice_call(monkeypatch, {"id": "synthetic", "type": "short_answer",
                                                 "reference_answer": "trusted reference", "kp_id": 1}, given)
    assert result["pending"] and records == []


@pytest.mark.parametrize("given,correct", [("a", True), ("B", False)])
def test_only_confirmed_objective_practice_is_recorded(monkeypatch, given, correct):
    result, records = practice_call(monkeypatch, {"id": "synthetic", "type": "choice", "answer": "A", "kp_id": 1}, given)
    assert not result["pending"] and len(records) == 1
    assert records[0]["correct"] is correct and records[0]["kp_ids"] == [1]


def test_ambiguous_choice_practice_api_does_not_record_wrong_or_right(monkeypatch):
    result, records = practice_call(monkeypatch, {"id": "synthetic", "type": "choice", "answer": "A"}, "A/B")
    assert result["pending"] and records == []


@pytest.mark.parametrize("exercise_id", ["missing_12", "preset_12", "generic_12"])
def test_practice_api_fallback_cannot_silently_use_another_question(monkeypatch, exercise_id):
    monkeypatch.setattr(exercise, "get_exercises", lambda *args, **kwargs: [{"id": "J001", "type": "judge", "answer": "错"}])
    with pytest.raises(HTTPException) as error:
        practice_call(monkeypatch, None, exercise_id=exercise_id)
    assert error.value.status_code == 404


def test_exact_generated_exercise_fallback_remains_available(monkeypatch):
    monkeypatch.setattr(exercise, "get_exercises", lambda *args, **kwargs: [{"id": "preset_999", "type": "short_answer", "answer": "reference"}])
    result, records = practice_call(monkeypatch, None, exercise_id="preset_999")
    assert result["pending"] and records == []
