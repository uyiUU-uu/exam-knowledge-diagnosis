"""评分完整性、核心证据和独立教师评估的离线回归测试。"""
import json
import math

import pytest

from grading.code_analyzer import DimensionScore
from grading.dimension_mapper import (
    build_answer_record, dims_to_kp_mastery, programming_overall, programming_record,
    short_answer_record, weighted_average, collect_question_kps,
)
from grading.eval_calibration import (
    CalibrationCriteria, load_teacher_samples, main, run_calibration,
)
from grading.grader import Grader
from grading.llm_client import LLMClient
from grading.rubric import dimensions_for, TYPE_SHORT_ANSWER, TYPE_PROGRAMMING


class OfflineLLM:
    def is_available(self):
        return False


class FixedLLM:
    def __init__(self, output=None, value=.8):
        self.output, self.value = output, value

    def is_available(self):
        return True

    def score_dimensions(self, question, answer, dimensions):
        if self.output is not None:
            return self.output
        return {dim.id: {"score": self.value, "reason": "离线测试维度证据"} for dim in dimensions}

    score_short_answer = score_dimensions


@pytest.fixture(autouse=True)
def offline_sandbox(monkeypatch):
    # Tests may replace this deterministic stub; Docker/real model calls are never used.
    monkeypatch.setattr("grading.code_runner.judge", lambda *args: {
        "executed": False, "passed": None, "reason": "离线测试", "cases": []})


@pytest.fixture
def questions():
    return {
        "SA": {"id": "SA", "type": "short_answer", "kp_id": 44, "score": 20,
               "stem": "解释指针和数组区别", "reference_answer": "类型和存储方式不同"},
        "PROG": {"id": "PROG", "type": "programming", "kp_id": 23, "score": 30,
                 "stem": "输出输入的整数", "test_cases": [{"input": "1", "expected_output": "1"}]},
        "OBJ": {"id": "OBJ", "type": "single_choice", "kp_id": 2, "answer": "A"},
    }


CODE = '#include<stdio.h>\nint main(){int n;scanf("%d",&n);printf("%d",n);return 0;}'


def test_partial_short_answer_retains_evidence_without_formal_grade(questions):
    report = Grader(FixedLLM({"D101": {"score": 1., "reason": "仅一个维度"}}), questions.get).grade_submission("S1", {"SA": "有区别"})
    result = report["short_answer"][0]
    assert result["pending"] and result["overall"] is None
    assert result["provisional_overall"] == 1.
    assert result["dimensions"]["D101"]["score"] == 1.
    assert result["dimensions"]["D102"]["score"] is None
    assert result["scoring_status"]["coverage"] == round(1 / 12, 4)
    assert result["record"] is None and result["kp_mastery"] == {}
    assert report["answer_records"] == [] and report["kp_mastery"] == {}
    assert report["needs_review"][0]["question_id"] == "SA"


@pytest.mark.parametrize("value", [0., .5, 1.])
def test_complete_short_answer_keeps_rubric_scale_and_continuous_label(questions, value):
    report = Grader(FixedLLM(value=value), questions.get).grade_submission("S1", {"SA": "类型和存储方式不同"})
    result = report["short_answer"][0]
    assert not result["pending"] and result["scoring_status"]["complete"]
    assert result["overall"] == value  # No unexplained linear score boost.
    assert report["answer_records"][0]["kp_scores"]["44"] == pytest.approx(value)


@pytest.mark.parametrize("item", [
    {"score": True}, {"score": 1.1}, {"score": -.1}, {"score": float("nan")},
    {"score": float("inf")}, {"score": "1"}, {"reason": "缺失score"},
    {"score": .8, "reason": []}, None, [],
])
def test_illegal_scores_trigger_review_instead_of_clamping(questions, item):
    output = {dim.id: {"score": .8, "reason": "有效"} for dim in dimensions_for(TYPE_SHORT_ANSWER)}
    output["D101"] = item
    report = Grader(FixedLLM(output), questions.get).grade_submission("S1", {"SA": "作答"})
    result = report["short_answer"][0]
    assert result["pending"] and result["overall"] is None
    assert result["dimensions"]["D101"]["score"] is None
    assert "D101" in result["scoring_status"]["invalid_dimensions"]
    assert result["dimensions"]["D102"]["score"] == .8
    assert report["answer_records"] == []
    json.dumps(report, allow_nan=False)


def test_llm_exception_and_blank_answer_are_reviewable(questions):
    class BrokenLLM(FixedLLM):
        def score_short_answer(self, *args):
            raise ValueError("模型错误")
    for answer in ("学生作答", ""):
        report = Grader(BrokenLLM(), questions.get).grade_submission("S1", {"SA": answer})
        assert report["short_answer"][0]["pending"]
        assert report["needs_review"] and report["answer_records"] == []


def test_static_programming_is_provisional_and_explains_core_uncertainty(questions):
    report = Grader(OfflineLLM(), questions.get).grade_submission("S1", {"PROG": CODE})
    result = report["programming"][0]
    assert result["pending"] and result["overall"] is None
    assert result["provisional_overall"] is not None
    assert result["dimensions"]["D003"]["approximated"]
    assert result["scoring_status"]["unverified_core_dimensions"] == ["D003"]
    assert "静态近似" in result["note"]
    assert report["answer_records"] == [] and report["kp_mastery"] == {}


def test_llm_must_score_core_logic_not_only_open_dimensions(questions):
    from grading.code_analyzer import DETECTORS
    output = {dim.id: {"score": .8, "reason": "开放维度有效"}
              for dim in dimensions_for(TYPE_PROGRAMMING) if dim.detect == "llm"
              or (dim.detect == "static" and dim.id not in DETECTORS)}
    result = Grader(FixedLLM(output), questions.get).grade_submission("S1", {"PROG": CODE})["programming"][0]
    assert result["scoring_status"]["coverage"] == 1.
    assert result["scoring_status"]["unverified_core_dimensions"] == ["D003"]
    assert result["pending"] and result["record"] is None


def test_complete_programming_can_use_verified_llm_logic(questions):
    questions["PROG"]["kp_ids"] = [23, 44]
    report = Grader(FixedLLM(), questions.get).grade_submission("S1", {"PROG": CODE})
    result = report["programming"][0]
    assert result["scoring_status"]["complete"] and not result["pending"]
    assert result["dimensions"]["D003"]["method"] == "llm"
    assert len(report["answer_records"]) == 1
    labels = report["answer_records"][0]["kp_scores"]
    assert labels["23"] != labels["44"]  # Different per-dimension evidence survives.


def test_programming_mastery_only_covers_explicit_question_knowledge(questions):
    report = Grader(FixedLLM(), questions.get).grade_submission("S1", {"PROG": CODE})
    assert set(report["kp_mastery"]) == {"23"}
    assert report["answer_records"][0]["kp_ids"] == [23]
    assert set(report["answer_records"][0]["kp_scores"]) == {"23"}
    assert report["programming"][0]["dimensions"]["D019"]["score"] == .8
    assert "44" not in report["mastery_by_question"]["PROG"]


def test_declared_rubric_can_map_knowledge_only_without_explicit_kps(questions):
    q = questions["PROG"]
    q.pop("kp_id")
    q["rubric_ids"] = ["D019", "D031"]
    assert collect_question_kps(q) == [44, 63]
    report = Grader(FixedLLM(), questions.get).grade_submission("S1", {"PROG": CODE})
    assert set(report["kp_mastery"]) == {"44", "63"}
    q["kp_ids"] = [36]
    assert collect_question_kps(q) == [36]  # Explicit course/question labels take precedence.


def test_generic_rubric_without_question_binding_creates_no_kp_evidence(questions):
    questions["PROG"].pop("kp_id")
    report = Grader(FixedLLM(), questions.get).grade_submission("S1", {"PROG": CODE})
    assert not report["programming"][0]["pending"]
    assert report["kp_mastery"] == {}
    assert report["answer_records"] == []


def test_short_answer_multi_kp_uses_only_declared_targets(questions):
    questions["SA"]["kp_ids"] = [43, 44]
    report = Grader(FixedLLM(), questions.get).grade_submission("S1", {"SA": "题目规定的概念"})
    assert set(report["kp_mastery"]) == {"43", "44"}
    assert report["answer_records"][0]["kp_ids"] == [44, 43]


def test_sandbox_logic_cannot_be_overwritten_and_missing_rubric_still_reviews(questions, monkeypatch):
    monkeypatch.setattr("grading.code_runner.judge", lambda *args: {
        "executed": True, "passed": False, "reason": "", "cases": [{"passed": False}]})
    report = Grader(FixedLLM(value=1.), questions.get).grade_submission("S1", {"PROG": CODE})
    result = report["programming"][0]
    assert not result["pending"]
    assert result["dimensions"]["D003"]["score"] == 0.
    assert result["dimensions"]["D003"]["method"] == "sandbox"
    report = Grader(OfflineLLM(), questions.get).grade_submission("S1", {"PROG": CODE})
    assert report["programming"][0]["pending"] and report["answer_records"] == []


def test_empty_sandbox_cases_do_not_certify_core_logic(questions, monkeypatch):
    monkeypatch.setattr("grading.code_runner.judge", lambda *args: {
        "executed": True, "passed": True, "reason": "", "cases": []})
    output = {dim.id: {"score": .8, "reason": "有效"}
              for dim in dimensions_for(TYPE_PROGRAMMING) if dim.detect == "llm"}
    result = Grader(FixedLLM(output), questions.get).grade_submission("S1", {"PROG": CODE})["programming"][0]
    assert result["pending"] and result["dimensions"]["D003"]["approximated"]


def test_static_default_placeholders_do_not_count_as_scored_dimensions(questions, monkeypatch):
    from grading import code_analyzer
    real_analyze = code_analyzer.analyze_code
    def placeholder(*args, **kwargs):
        result = real_analyze(*args, **kwargs)
        result["D001"].score = .7
        result["D001"].note = "default"
        return result
    monkeypatch.setattr(code_analyzer, "analyze_code", placeholder)
    result = Grader(OfflineLLM(), questions.get).grade_submission("S1", {"PROG": CODE})["programming"][0]
    assert result["pending"] and result["dimensions"]["D001"]["score"] is None
    assert "D001" in result["scoring_status"]["missing_dimensions"]


@pytest.mark.parametrize("text", [
    '{"D101":{"score":1.4}}', '{"D101":{"score":true}}',
    '{"D101":{"reason":"缺失分数"}}', '{"D101":{"score":NaN}}',
    '{"D101":{"score":"1"}}', '{"D101":[]}',
])
def test_llm_parser_returns_invalid_markers_for_illegal_fields(text):
    parsed = LLMClient._parse_scores(text, dimensions_for(TYPE_SHORT_ANSWER))
    assert parsed["D101"]["score"] is None and parsed["D101"]["invalid"]


def test_llm_parser_rejects_duplicate_keys_and_preserves_zero():
    dims = dimensions_for(TYPE_SHORT_ANSWER)
    assert LLMClient._parse_scores('{"D101":{"score":0},"D101":{"score":1}}', dims) == {}
    assert LLMClient._parse_scores('{"D101":{"score":0,"reason":"没有正确要点"}}', dims)["D101"]["score"] == 0.


def test_llm_parser_requires_object_root_and_accepts_json_code_fence():
    dims = dimensions_for(TYPE_SHORT_ANSWER)
    assert LLMClient._parse_scores('[{"D101":{"score":1}}]', dims) == {}
    parsed = LLMClient._parse_scores('```json\n{"D101":{"score":.8}}\n```', dims)
    assert parsed == {}  # .8 is not valid JSON; silently repairing it would hide malformed output.
    parsed = LLMClient._parse_scores('```json\n{"D101":{"score":0.8}}\n```', dims)
    assert parsed["D101"]["score"] == .8


def test_mapper_ignores_invalid_scores_without_assigning_missing_zero(questions):
    scores = {
        "D101": DimensionScore("D101", "有效", [], .8, 1, "llm"),
        "D102": DimensionScore("D102", "未判", [], None, 1, "llm"),
        "D103": DimensionScore("D103", "非法", [], math.nan, 1, "llm"),
    }
    assert weighted_average(scores) == .8
    assert dims_to_kp_mastery(scores, 44)[44].source_dims == ["D101"]
    assert short_answer_record("S1", questions["SA"], .8, dim_scores=scores) is None
    assert programming_overall(scores) is None
    assert programming_record("S1", questions["PROG"], scores) is None
    assert build_answer_record("S1", questions["OBJ"], 1)["kp_scores"] == {"2": 1.}


def _teacher_rows(count=20, shift=0.):
    return [{"question_id": f"Q{i}", "human_score": .3 + .5 * i / count,
             "model_score": .3 + .5 * i / count + shift} for i in range(count)]


def test_high_correlation_cannot_mask_twenty_point_bias():
    result = run_calibration(samples=_teacher_rows(shift=-.2), dataset_role="test", independent=True)
    assert result["pearson_corr"] == 1.
    assert result["mean_abs_error"] == .2 and result["mean_bias"] == -.2
    assert result["agree_rate"] == 0. and result["coverage"] == 1.
    assert result["acceptance_checks"]["mae"] is False and result["pass"] is False


def test_calibration_requires_mae_even_when_within_agreement_tolerance():
    result = run_calibration(samples=_teacher_rows(shift=.12), dataset_role="test", independent=True)
    assert result["agree_rate"] == 1. and result["pearson_corr"] == 1.
    assert result["pass"] is False


def test_calibration_missing_scores_reduce_coverage_and_agreement():
    rows = _teacher_rows()
    for row in rows[:4]:
        row["model_score"] = None
    result = run_calibration(samples=rows, dataset_role="test", independent=True,
                             criteria=CalibrationCriteria(min_samples=2, min_agree_rate=.7))
    assert result["coverage"] == .8 and result["agree_rate"] == .8
    assert result["mean_abs_error"] == 0.
    assert result["unscored_samples"] == 4 and result["pass"] is False
    assert result["acceptance_checks"]["coverage"] is False


def test_pregraded_pending_results_are_excluded_from_formal_coverage():
    rows = _teacher_rows()
    rows[0]["pending"] = True
    result = run_calibration(samples=rows, dataset_role="test", independent=True)
    assert result["samples"] == 19 and result["coverage"] == .95
    assert result["pass"] is False  # Only 19 formally scored samples vs minimum 20.


@pytest.mark.parametrize("role,independent,expected", [("tuning", True, False), ("test", False, False), ("test", True, True)])
def test_only_declared_independent_test_data_can_pass(role, independent, expected):
    result = run_calibration(samples=_teacher_rows(), dataset_role=role, independent=independent)
    assert result["pass"] is expected
    assert result["evaluation_eligible"] is expected


def test_builtin_tuning_examples_cannot_certify_effectiveness():
    result = run_calibration(llm_client=OfflineLLM(), dataset_role="test", independent=True)
    assert not result["evaluation_eligible"] and not result["pass"]


@pytest.mark.parametrize("score", [True, -1., 100., math.nan, "0.8"])
def test_invalid_teacher_labels_are_rejected(score):
    with pytest.raises(ValueError):
        run_calibration(samples=[{"question_id": "Q", "human_score": score, "model_score": .8}])


def test_teacher_json_cli_is_offline_and_writes_traceable_report(tmp_path, monkeypatch, capsys):
    def no_network(*args, **kwargs):
        raise AssertionError("离线评价不应调用模型")
    monkeypatch.setattr(LLMClient, "_chat", no_network)
    source = tmp_path / "teacher.json"
    output = tmp_path / "evaluation.json"
    source.write_text(json.dumps({"dataset_role": "test", "dataset_id": "teacher-holdout-v1", "samples": _teacher_rows()}), encoding="utf-8")
    assert main(["--samples", str(source), "--independent", "--output", str(output)]) == 0
    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["dataset_id"] == "teacher-holdout-v1" and result["pass"]
    assert result["criteria"]["max_mae"] == .1
    assert json.loads(capsys.readouterr().out)["pass"]


def test_teacher_csv_blank_model_score_stays_unscored(tmp_path):
    source = tmp_path / "teacher.csv"
    source.write_text("question_id,answer,human_score,model_score\nQ1,作答,0.7,\nQ2,另一作答,0.8,0.8\n", encoding="utf-8")
    rows, metadata = load_teacher_samples(source)
    assert rows[0]["model_score"] is None and metadata == {}
    result = run_calibration(samples=rows, criteria=CalibrationCriteria(min_samples=2))
    assert result["coverage"] == .5 and result["mean_abs_error"] == 0.


def test_teacher_input_cannot_silently_fall_back_to_builtin_samples(tmp_path):
    source = tmp_path / "missing-samples.json"
    source.write_text('{"dataset_role":"test"}', encoding="utf-8")
    with pytest.raises(ValueError):
        load_teacher_samples(source)


def test_teacher_snapshot_must_have_consistent_question_identity():
    row = {"question_id": "Q1", "human_score": .8, "model_score": .8,
           "question": {"id": "Q2", "type": "short_answer"}}
    with pytest.raises(ValueError, match="question_id"):
        run_calibration(samples=[row])


@pytest.mark.parametrize("content", [
    "question_id,human_score,human_score\nQ1,0.8,0.9\n",
    "question_id,human_score,model_score\nQ1,0.8\n",
    "question_id,human_score\nQ1,0.8,0.9\n",
])
def test_ambiguous_teacher_csv_shape_is_rejected(tmp_path, content):
    source = tmp_path / "bad.csv"
    source.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError):
        load_teacher_samples(source)
