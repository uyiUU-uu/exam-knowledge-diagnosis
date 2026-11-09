"""独立知识点标签评估的文件边界与指标口径，全程使用临时数据。"""
import json

import pytest

from utils.diagnosis_evaluation_cli import load_predictions, load_reference, main


def _files(tmp_path, labels=None, predictions=None):
    teacher = tmp_path / "teacher.json"
    model = tmp_path / "predictions.json"
    teacher.write_text(json.dumps({
        "dataset_id": "test-only-holdout", "dataset_role": "test", "source": "unit-test",
        "labels": labels or [
            {"student_id": "S1", "kp_id": 1, "mastery": .2},
            {"student_id": "S1", "kp_id": 2, "mastery": .8},
            {"student_id": "S2", "kp_id": 1, "mastery": .2},
            {"student_id": "S2", "kp_id": 2, "mastery": .8},
            {"student_id": "S3", "kp_id": 1, "mastery": .2},
        ]}), encoding="utf-8")
    model.write_text(json.dumps({"model_version": "local-test-v1", "predictions": predictions if predictions is not None else {
        "S1": {"1": .2, "2": .2}, "S2": {"1": .8, "2": .8}, "S3": {"1": None},
    }}), encoding="utf-8")
    return teacher, model


def test_no_labels_report_unverified_and_no_invented_metrics(capsys):
    assert main([]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "未验证" and not result["evaluation_eligible"]
    assert result["metrics"]["f1"] is None and result["metrics"]["coverage"] is None


def test_cli_reports_knowledge_precision_recall_f1_mae_and_missing_coverage(tmp_path, capsys):
    teacher, model = _files(tmp_path)
    output = tmp_path / "evaluation.json"
    assert main(["--reference", str(teacher), "--predictions", str(model), "--independent", "--output", str(output)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result == json.loads(output.read_text(encoding="utf-8"))
    assert result["status"] == "已评估独立测试标签"
    assert result["reference"]["dataset_id"] == "test-only-holdout"
    assert result["prediction"]["model_version"] == "local-test-v1"
    metrics = result["metrics"]
    assert (metrics["tp"], metrics["fp"], metrics["fn"], metrics["tn"]) == (1, 1, 1, 1)
    assert metrics["reference_pairs"] == 5 and metrics["evaluated_pairs"] == 4
    assert metrics["coverage"] == .8
    assert metrics["precision"] == metrics["recall"] == metrics["f1"] == .5
    assert metrics["mean_absolute_error"] == pytest.approx(.3)


def test_independence_and_test_split_are_both_required(tmp_path, capsys):
    teacher, model = _files(tmp_path)
    main(["--reference", str(teacher), "--predictions", str(model)])
    assert json.loads(capsys.readouterr().out)["status"] == "未验证"
    main(["--reference", str(teacher), "--predictions", str(model), "--independent", "--dataset-role", "tuning"])
    assert json.loads(capsys.readouterr().out)["status"] == "未验证"


def test_threshold_endpoint_is_not_weak_and_undefined_metrics_are_null(tmp_path, capsys):
    teacher, model = _files(tmp_path, labels=[{"student_id": "S1", "kp_id": 1, "mastery": .4}], predictions={"S1": {"1": .4}})
    main(["--reference", str(teacher), "--predictions", str(model), "--independent"])
    metrics = json.loads(capsys.readouterr().out)["metrics"]
    assert metrics["tn"] == 1 and metrics["tp"] == 0
    assert metrics["precision"] is None and metrics["recall"] is None and metrics["f1"] is None


def test_all_missing_predictions_do_not_claim_evaluation(tmp_path, capsys):
    teacher, model = _files(tmp_path, predictions={})
    main(["--reference", str(teacher), "--predictions", str(model), "--independent"])
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "未验证" and result["metrics"]["coverage"] == 0.
    assert result["metrics"]["mean_absolute_error"] is None


@pytest.mark.parametrize("value", [True, None, -1, 2, "0.8", float("nan"), float("inf")])
def test_teacher_invalid_or_unfilled_labels_are_rejected(tmp_path, value):
    teacher, _ = _files(tmp_path, labels=[{"student_id": "S1", "kp_id": 1, "mastery": value}])
    with pytest.raises(ValueError):
        load_reference(teacher)


def test_duplicate_student_kp_labels_cannot_inflate_sample_counts(tmp_path):
    row = {"student_id": "S1", "kp_id": 1, "mastery": .8}
    teacher, _ = _files(tmp_path, labels=[row, row])
    with pytest.raises(ValueError, match="重复"):
        load_reference(teacher)


def test_teacher_csv_uses_explicit_string_student_ids(tmp_path):
    teacher = tmp_path / "teacher.csv"
    teacher.write_text("student_id,kp_id,mastery\n001,23,0.2\n002,36,0.8\n", encoding="utf-8")
    scores, metadata = load_reference(teacher)
    assert scores == {"001": {"23": .2}, "002": {"36": .8}} and metadata == {}


@pytest.mark.parametrize("text", [
    "student_id,kp_id,mastery,mastery\nS1,1,0.2,0.8\n",
    "student_id,kp_id,mastery\nS1,1\n",
    "student_id,kp_id,mastery\nS1,1,0.2,extra\n",
    "student_id,kp_id,mastery\nS1,1,\n",
])
def test_teacher_csv_ambiguity_and_blank_template_scores_fail(tmp_path, text):
    teacher = tmp_path / "teacher.csv"
    teacher.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError):
        load_reference(teacher)


def test_prediction_pending_rows_remain_missing(tmp_path):
    predictions = tmp_path / "predictions.json"
    predictions.write_text(json.dumps({"predictions": [
        {"student_id": "S1", "kp_id": 1, "mastery": .8, "pending": True},
    ]}), encoding="utf-8")
    scores, _ = load_predictions(predictions)
    assert scores == {"S1": {"1": None}}


def test_normalized_duplicate_prediction_knowledge_ids_are_rejected(tmp_path):
    predictions = tmp_path / "predictions.json"
    predictions.write_text('{"predictions":{"S1":{"01":0.2,"1":0.8}}}', encoding="utf-8")
    with pytest.raises(ValueError, match="重复"):
        load_predictions(predictions)


def test_duplicate_json_keys_cannot_silently_replace_prediction(tmp_path):
    predictions = tmp_path / "predictions.json"
    predictions.write_text('{"predictions":{"S1":{"1":0.2,"1":0.8}}}', encoding="utf-8")
    with pytest.raises(ValueError, match="重复"):
        load_predictions(predictions)


def test_reference_and_predictions_are_required_together(tmp_path):
    teacher, _ = _files(tmp_path)
    with pytest.raises(SystemExit) as error:
        main(["--reference", str(teacher)])
    assert error.value.code == 2
