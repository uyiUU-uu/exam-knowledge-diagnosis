"""只使用临时小样本检查统计基线、共同分割和消融模型比较。"""
import csv
import json

import numpy as np
import pytest
import torch

from tools.evaluate_diagnosis_models import load_data, main, run_comparison
from utils.answer_baseline import StudentKPBaseline, answer_metrics, evaluate_answer_baseline
from utils.diagnosis_evaluation_cli import load_predictions
from utils.metrics import compute_auc


def _split(students, kps, labels):
    ids = np.asarray(kps, dtype=int)
    return np.asarray(students, dtype=int), ids, (ids > 0).astype(float), np.asarray(labels, dtype=float)


def test_baseline_fits_only_training_labels_and_smooths_seen_pairs():
    train = _split([1, 1], [[1], [1]], [0, 0])
    positive = _split([1], [[1]], [1])
    negative = _split([1], [[1]], [0])
    baseline = StudentKPBaseline().fit(train)
    assert baseline.mastery(1, 1) == .25
    assert baseline.predict(positive)[0] == baseline.predict(negative)[0] == .25
    result = evaluate_answer_baseline(train, positive)
    assert result["rmse"] == .75 and result["auc"] is None
    assert result["diagnosis_evaluated"] is False
    assert result["train_samples"] == 2


def test_multikp_baseline_uses_geometric_mean_and_unseen_prior():
    train = _split([1, 1], [[1], [2]], [1, 0])
    test = _split([1, 2], [[1, 2], [1, 2]], [1, 0])
    baseline = StudentKPBaseline().fit(train)
    expected = np.sqrt((2 / 3) * (1 / 3))
    assert baseline.predict(test).tolist() == pytest.approx([expected, .5])
    assert evaluate_answer_baseline(train, test)["unseen_student_kp_pairs"] == 2


def test_auc_matches_shared_metrics_with_ties():
    predictions, labels = [.5, .5, .2, .8], [0, 1, 0, 1]
    assert answer_metrics(predictions, labels)["auc"] == compute_auc(predictions, labels) == .875
    assert answer_metrics([.5, .5], [0, 1])["auc"] == .5


@pytest.fixture
def tiny_csv(tmp_path):
    path = tmp_path / "tiny.csv"
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["student_id", "question_id", "kp_ids", "correct"])
        for sid in range(3):
            for qid in range(12):
                writer.writerow([f"00{sid}", f"Q{qid}", json.dumps([1 + qid % 2]), int((sid + qid) % 3 != 0)])
        # Repeated student/question records must not cross splits.
        writer.writerow(["000", "Q0", "[1]", 0])
    return path


@pytest.fixture(autouse=True)
def small_cpu_test():
    old = torch.get_num_threads()
    torch.set_num_threads(1)
    yield
    torch.set_num_threads(old)


def _run(data, directory):
    return run_comparison(data, directory, num_kp=2, epochs=2, embed_dim=4,
                          batch_size=16, dropout=0., seed=17, patience=2, source_type="synthetic")


def test_variants_share_split_choose_validation_best_and_export_predictions(tiny_csv, tmp_path):
    original = tiny_csv.read_bytes()
    output = tmp_path / "experiment"
    report = _run(tiny_csv, output)
    assert report["evaluation_task"] == "answer_prediction"
    assert report["knowledge_point_diagnosis_status"] == "未验证"
    assert not report["teaching_effectiveness_verified"]
    assert report["split"]["train_samples"] + report["split"]["val_samples"] + report["split"]["test_samples"] == 37
    arrays = np.load(output / "splits.npz")
    pairs = {name: set(zip(arrays[name + "_0"].tolist(), arrays[name + "_4"].tolist()))
             for name in ("train", "val", "test")}
    assert not pairs["train"] & pairs["val"] and not pairs["train"] & pairs["test"] and not pairs["val"] & pairs["test"]
    for variant in ("baseline", "no_graph", "graph"):
        values, _ = load_predictions(output / variant / "student_kp_predictions.json")
        assert set(values) == {"000", "001", "002"}
        assert report["variants"][variant]["test"]["samples"] == report["split"]["test_samples"]
        if variant != "baseline":
            history = json.loads((output / variant / "training_history.json").read_text(encoding="utf-8"))
            best = min(history, key=lambda entry: entry["validation"]["answer_bce"])
            assert report["variants"][variant]["best_epoch"] == best["epoch"]
            assert (output / variant / "best_model.pt").exists()
    assert tiny_csv.read_bytes() == original


def test_fixed_seed_comparison_is_reproducible(tiny_csv, tmp_path):
    first = _run(tiny_csv, tmp_path / "first")
    second = _run(tiny_csv, tmp_path / "second")
    assert first == second
    for variant in ("baseline", "no_graph", "graph"):
        for filename in ("test_answer_predictions.json", "student_kp_predictions.json"):
            assert (tmp_path / "first" / variant / filename).read_text(encoding="utf-8") == (tmp_path / "second" / variant / filename).read_text(encoding="utf-8")


def test_test_labels_do_not_change_fitted_weights_or_predictions(tiny_csv, tmp_path):
    first_dir = tmp_path / "first"
    _run(tiny_csv, first_dir)
    processor = load_data(tiny_csv, 2)
    _, _, test, _ = processor.train_val_test_split(seed=17)
    reverse_students = {sid: raw for raw, sid in processor.student_map.items()}
    reverse_questions = {qid: raw for raw, qid in processor.question_map.items()}
    test_pairs = {(reverse_students[int(sid)], reverse_questions[int(qid)]) for sid, qid in zip(test[0], test[4])}
    with tiny_csv.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    for row in rows:
        if (row["student_id"], row["question_id"]) in test_pairs:
            row["correct"] = str(1 - int(row["correct"]))
    flipped = tmp_path / "flipped.csv"
    with flipped.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    second_dir = tmp_path / "second"
    _run(flipped, second_dir)
    for variant in ("baseline", "no_graph", "graph"):
        first = json.loads((first_dir / variant / "test_answer_predictions.json").read_text(encoding="utf-8"))
        second = json.loads((second_dir / variant / "test_answer_predictions.json").read_text(encoding="utf-8"))
        assert [row["prediction"] for row in first] == [row["prediction"] for row in second]
        if variant != "baseline":
            a = torch.load(first_dir / variant / "best_model.pt", weights_only=True)
            b = torch.load(second_dir / variant / "best_model.pt", weights_only=True)
            assert a["best_epoch"] == b["best_epoch"]
            assert all(torch.equal(value, b["state_dict"][key]) for key, value in a["state_dict"].items())


def test_existing_artifacts_are_not_overwritten(tiny_csv, tmp_path):
    output = tmp_path / "experiment"
    run_comparison(tiny_csv, output, variants=["baseline"], num_kp=2)
    before = (output / "comparison.json").read_bytes()
    with pytest.raises(ValueError, match="已有"):
        run_comparison(tiny_csv, output, variants=["baseline"], num_kp=2)
    assert (output / "comparison.json").read_bytes() == before


def test_cli_baseline_outputs_a_separate_report(tiny_csv, tmp_path, capsys):
    output = tmp_path / "cli"
    assert main(["--data", str(tiny_csv), "--outputdir", str(output), "--variants", "baseline", "--num-kp", "2"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert set(report["variants"]) == {"baseline"} and (output / "comparison.json").exists()
