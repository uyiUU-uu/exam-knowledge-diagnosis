"""独立教师知识点标签评估；无真实标签时明确报告未验证，不生成演示指标。

python -m utils.diagnosis_evaluation_cli --reference teacher_labels.csv \
    --predictions predictions.json --dataset-role test --independent --output evaluation.json
输入模板与解释见 DIAGNOSIS_EVALUATION_GUIDE.md。
"""
import argparse
import csv
import json
import math
from numbers import Real
from pathlib import Path

from .diagnosis_evaluation import evaluate_weak_labels


def _load_json(stream):
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"JSON 字段重复：{key}")
            result[key] = value
        return result
    return json.load(stream, object_pairs_hook=unique_object)


def _score(value, *, allow_missing=False):
    if value is None and allow_missing:
        return None
    if (not isinstance(value, Real) or isinstance(value, bool)
            or not math.isfinite(value) or not 0 <= value <= 1):
        raise ValueError("mastery 必须是 0~1 的有限数值；教师空标签不能参与评估")
    return float(value)


def _kp_id(value):
    if isinstance(value, bool):
        raise ValueError("kp_id 必须为正整数")
    try:
        normalized = int(value)
    except (ValueError, TypeError, OverflowError) as error:
        raise ValueError("kp_id 必须为正整数") from error
    if normalized <= 0 or (isinstance(value, Real) and normalized != value):
        raise ValueError("kp_id 必须为正整数")
    return str(normalized)


def _student_id(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("student_id 必须是非空字符串")
    return value.strip()


def _rows_to_map(rows, *, prediction=False):
    if not isinstance(rows, list) or (not rows and not prediction):
        raise ValueError("教师标签必须为非空 labels 列表")
    scores = {}
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise ValueError(f"第 {index} 条标签必须为对象")
        sid, kp = _student_id(row.get("student_id")), _kp_id(row.get("kp_id"))
        if kp in scores.get(sid, {}):
            raise ValueError(f"重复的学生知识点标签：{sid}/{kp}")
        value = _score(row.get("mastery"), allow_missing=prediction)
        if prediction and "pending" in row:
            if not isinstance(row["pending"], bool):
                raise ValueError("预测 pending 必须是 JSON 布尔值")
            if row["pending"]:
                value = None
        scores.setdefault(sid, {})[kp] = value
    return scores


def load_reference(path):
    """JSON: {labels:[student_id,kp_id,mastery], dataset_role,...}；CSV 同名列。"""
    path = Path(path)
    if path.suffix.lower() == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            headers = reader.fieldnames or []
            if (len(headers) != len(set(headers))
                    or not {"student_id", "kp_id", "mastery"}.issubset(headers)):
                raise ValueError("教师 CSV 必须包含唯一的 student_id、kp_id、mastery 列")
            rows = list(reader)
        for index, row in enumerate(rows, 1):
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f"CSV 第 {index} 行列数与表头不一致")
            try:
                row["mastery"] = float(row["mastery"])
            except (TypeError, ValueError) as error:
                raise ValueError(f"CSV 第 {index} 行 mastery 为空或不是数字") from error
        return _rows_to_map(rows), {}
    with path.open(encoding="utf-8-sig") as stream:
        data = _load_json(stream)
    if isinstance(data, list):
        return _rows_to_map(data), {}
    if not isinstance(data, dict):
        raise ValueError("教师 JSON 必须包含 labels 列表")
    labels = _rows_to_map(data.get("labels"))
    metadata = {key: data.get(key) for key in ("dataset_id", "dataset_role", "source", "collected_at")}
    return labels, metadata


def load_predictions(path):
    """JSON predictions: {student_id: {kp_id: mastery|null}} 或逐对列表。"""
    with Path(path).open(encoding="utf-8-sig") as stream:
        data = _load_json(stream)
    if not isinstance(data, dict):
        raise ValueError("预测 JSON 必须是含 predictions 字段的对象")
    raw = data.get("predictions")
    if isinstance(raw, list):
        predictions = _rows_to_map(raw, prediction=True)
    elif isinstance(raw, dict):
        predictions = {}
        for student, values in raw.items():
            sid = _student_id(student)
            if sid in predictions or not isinstance(values, dict):
                raise ValueError("预测学生 ID 重复或知识点映射格式非法")
            predictions[sid] = {}
            for kp, score in values.items():
                normalized_kp = _kp_id(kp)
                if normalized_kp in predictions[sid]:
                    raise ValueError(f"重复的预测知识点：{sid}/{normalized_kp}")
                predictions[sid][normalized_kp] = _score(score, allow_missing=True)
    else:
        raise ValueError("预测 JSON 必须包含 predictions 对象或列表")
    metadata = {key: data.get(key) for key in ("model_version", "evidence_version", "generated_at")}
    return predictions, metadata


def evaluate(reference, predictions, *, threshold=.4, independent=False, dataset_role="tuning",
             reference_metadata=None, prediction_metadata=None):
    threshold = _score(threshold)
    eligible = independent is True and dataset_role == "test"
    metrics = evaluate_weak_labels(predictions, reference, threshold=threshold)
    evaluated = metrics["evaluated_pairs"] > 0
    return {
        "status": "已评估独立测试标签" if eligible and evaluated else "未验证",
        "evaluation_eligible": eligible, "independence_declared": independent is True,
        "dataset_role": dataset_role, "metrics": metrics,
        "reference": reference_metadata or {}, "prediction": prediction_metadata or {},
        "note": ("独立性由数据提供方声明；指标只代表当前教师标签覆盖的学生和知识点，未自动证明部署效果。"
                 if eligible and evaluated else
                 "缺少可评估的独立教师测试标签，或输入仍为调参/验证用途；诊断效果未验证。"),
    }


def unverified_report():
    return {
        "status": "未验证", "evaluation_eligible": False,
        "metrics": {"reference_pairs": 0, "evaluated_pairs": 0, "coverage": None,
                    "precision": None, "recall": None, "f1": None, "mean_absolute_error": None},
        "note": "尚未提供真实学生的独立教师知识点标签与对应预测，不能报告诊断准确率；请填写模板后评估。",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="以独立教师知识点标签评估定位效果；不会用合成样例自证")
    parser.add_argument("--reference", help="教师知识点标签 JSON/CSV")
    parser.add_argument("--predictions", help="模型/统计诊断预测 JSON（必须使用相同学生和 KP ID）")
    parser.add_argument("--dataset-role", choices=("tuning", "validation", "test"))
    parser.add_argument("--independent", action="store_true", help="声明教师测试标签未用于选模或调参")
    parser.add_argument("--weak-threshold", type=float, default=.4, help="mastery 小于此值定义为薄弱，默认0.4")
    parser.add_argument("--output", help="保存评估 JSON")
    args = parser.parse_args(argv)
    if bool(args.reference) != bool(args.predictions):
        parser.error("必须同时提供 --reference 和 --predictions")
    try:
        if args.reference:
            reference, ref_metadata = load_reference(args.reference)
            predictions, pred_metadata = load_predictions(args.predictions)
            role = args.dataset_role or ref_metadata.get("dataset_role") or "tuning"
            report = evaluate(reference, predictions, threshold=args.weak_threshold,
                              independent=args.independent, dataset_role=role,
                              reference_metadata=ref_metadata, prediction_metadata=pred_metadata)
        else:
            report = unverified_report()
        output = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
        if args.output:
            Path(args.output).write_text(output + "\n", encoding="utf-8")
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
