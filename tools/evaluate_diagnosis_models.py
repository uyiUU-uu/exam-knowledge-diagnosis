"""同一独立分割上的作答预测比较；所有产物仅写指定输出目录。

python tools/evaluate_diagnosis_models.py --data exam.csv --outputdir comparison_run
这是作答预测实验，不是教师KP标签诊断或真实教学效果验收。
"""
import argparse
import csv
import hashlib
import io
import json
from pathlib import Path
import random
import sys

import numpy as np
import torch
from torch.utils.data import DataLoader, TensorDataset

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from data.data_processor import DataProcessor
from knowledge_graph.kg_builder import KnowledgeGraph
from model.diagnosis_model import CognitiveDiagnosisModel
from utils.answer_baseline import StudentKPBaseline, answer_metrics, evaluate_answer_baseline


def _write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def load_data(path, num_kp):
    """保留字符串ID，不读取生产处理器、模型权重或配置。"""
    processor = DataProcessor(num_kp)
    source = Path(path).read_bytes()
    processor.evaluation_source_sha256 = hashlib.sha256(source).hexdigest()
    # 用同一不可变输入快照加载和计算哈希，避免文件更新后报告的来源不匹配。
    with io.StringIO(source.decode("utf-8-sig"), newline="") as stream:
        reader = csv.DictReader(stream)
        headers = reader.fieldnames or []
        if (len(headers) != len(set(headers))
                or not {"student_id", "question_id", "kp_ids", "correct"}.issubset(headers)):
            raise ValueError("CSV需要唯一的student_id/question_id/kp_ids/correct列")
        for index, row in enumerate(reader, 2):
            try:
                if None in row or any(value is None for value in row.values()):
                    raise ValueError("列数与表头不一致")
                kps = json.loads(row["kp_ids"])
                if (not isinstance(kps, list) or not kps or
                        any(isinstance(k, bool) or not isinstance(k, int) or k < 1 for k in kps)):
                    raise ValueError("kp_ids必须为正整数JSON数组")
                if row["correct"] not in ("0", "1"):
                    raise ValueError("correct必须为0/1")
                scores = json.loads(row["kp_scores"]) if row.get("kp_scores") else None
                processor.add_record(row["student_id"], row["question_id"], kps, int(row["correct"]), kp_scores=scores)
            except (ValueError, TypeError) as error:
                raise ValueError(f"CSV第{index}行：{error}") from error
    if not processor.records:
        raise ValueError("CSV没有答题记录")
    return processor


def _adjacency(num_kp, graph_path=None):
    if graph_path:
        with Path(graph_path).open(encoding="utf-8") as stream:
            raw = json.load(stream)
        matrix = np.asarray(raw.get("adjacency_matrix") if isinstance(raw, dict) else raw, dtype=np.float32)
    else:
        graph = KnowledgeGraph()
        graph.build_graph()
        if num_kp > graph.max_id:
            raise ValueError("超过内置图谱KP范围时需要--graph-json提供对应邻接矩阵")
        matrix = graph.adjacency_matrix[:num_kp + 1, :num_kp + 1].copy()
    if matrix.shape != (num_kp + 1, num_kp + 1) or not np.isfinite(matrix).all() or (matrix < 0).any():
        raise ValueError("邻接矩阵必须是(num_kp+1)方阵、有限且非负")
    matrix[0, :] = matrix[:, 0] = 0
    return matrix


def _loader(split, batch_size, seed, *, shuffle=False):
    tensors = [torch.as_tensor(arr, dtype=torch.long if i in (0, 1, 4) else torch.float32)
               for i, arr in enumerate(split)]
    return DataLoader(TensorDataset(*tensors), batch_size=batch_size, shuffle=shuffle,
                      generator=torch.Generator().manual_seed(seed))


def _evaluate(model, split, batch_size):
    model.eval()
    predictions = []
    with torch.no_grad():
        for batch in _loader(split, batch_size, 0):
            predictions.extend(model.predict_question(batch[0], batch[1], batch[2], batch[4]).tolist())
    predictions = np.asarray(predictions, dtype=float)
    labels = np.asarray(split[3], dtype=float)
    clipped = np.clip(predictions, 1e-6, 1 - 1e-6)
    loss = float(-np.mean(labels * np.log(clipped) + (1 - labels) * np.log(1 - clipped)))
    return {**answer_metrics(predictions, labels), "answer_bce": loss}, predictions


def _train(model, train, val, directory, *, seed, epochs, batch_size, lr, patience):
    optimizer = torch.optim.Adam(model.parameters(), lr=lr, weight_decay=1e-4)
    loader = _loader(train, batch_size, seed, shuffle=True)
    best_loss, best_epoch, unchanged = float("inf"), 0, 0
    history = []
    checkpoint = directory / "best_model.pt"
    for epoch in range(1, epochs + 1):
        model.train()
        train_loss, count = 0., 0
        for batch in loader:
            optimizer.zero_grad()
            pred = model.predict_question(batch[0], batch[1], batch[2], batch[4])
            loss = torch.nn.functional.binary_cross_entropy(pred, batch[3])
            if len(batch) > 6 and batch[6].sum() > 0:
                mastery = model(batch[0], batch[1], batch[2])
                partial = torch.nn.functional.binary_cross_entropy(mastery.clamp(1e-6, 1 - 1e-6), batch[5], reduction="none")
                loss = loss + (partial * batch[6]).sum() / batch[6].sum()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.)
            optimizer.step()
            train_loss += float(loss.item()) * len(batch[0])
            count += len(batch[0])
        val_metrics, _ = _evaluate(model, val, batch_size)
        history.append({"epoch": epoch, "train_loss": train_loss / count, "validation": val_metrics})
        if val_metrics["answer_bce"] < best_loss:
            best_loss, best_epoch, unchanged = val_metrics["answer_bce"], epoch, 0
            torch.save({"state_dict": model.state_dict(), "best_epoch": epoch,
                        "selection": "minimum_val_answer_bce"}, checkpoint)
        else:
            unchanged += 1
        if unchanged >= patience:
            break
    model.load_state_dict(torch.load(checkpoint, map_location="cpu", weights_only=True)["state_dict"])
    _write_json(directory / "training_history.json", history)
    return best_epoch


def run_comparison(data, outputdir, *, variants=("baseline", "no_graph", "graph"), num_kp=65,
                   seed=42, val_ratio=.15, test_ratio=.15, epochs=20, batch_size=64,
                   embed_dim=16, lr=.001, dropout=.1, patience=5, graph_json=None,
                   source_type="unverified"):
    if (not variants or len(set(variants)) != len(variants) or
            any(name not in ("baseline", "no_graph", "graph") for name in variants)):
        raise ValueError("variants必须为不重复的baseline/no_graph/graph")
    if min(num_kp, epochs, batch_size, embed_dim, patience) < 1 or not np.isfinite(lr) or lr <= 0 or not 0 <= dropout < 1:
        raise ValueError("知识点数、训练参数和dropout无效")
    processor = load_data(data, num_kp)
    processor.source_type = source_type
    train, val, test, _ = processor.train_val_test_split(val_ratio=val_ratio, test_ratio=test_ratio, seed=seed)
    graph = _adjacency(num_kp, graph_json) if "graph" in variants else np.eye(num_kp + 1, dtype=np.float32)
    directory = Path(outputdir).resolve()
    if (directory / "comparison.json").exists() or any((directory / name).exists() for name in variants):
        raise ValueError("输出目录已有比较产物，请使用新的独立目录")
    directory.mkdir(parents=True, exist_ok=True)
    fingerprint = processor.evaluation_source_sha256
    manifest = {"seed": seed, "source_sha256": fingerprint, "source_type": source_type,
                "grouping": "student_question_pairs; every student reserved in training",
                "train_samples": len(train[0]), "val_samples": len(val[0]), "test_samples": len(test[0]),
                "val_ratio": val_ratio, "test_ratio": test_ratio}
    split_arrays = {f"{name}_{i}": array for name, split in (("train", train), ("val", val), ("test", test))
                    for i, array in enumerate(split)}
    np.savez_compressed(directory / "splits.npz", **split_arrays)
    _write_json(directory / "split_manifest.json", manifest)
    raw_students = {internal: raw for raw, internal in processor.student_map.items()}
    raw_questions = {internal: raw for raw, internal in processor.question_map.items()}
    kps = processor.get_all_kp_ids()
    results = {}
    for variant in variants:
        target = directory / variant
        target.mkdir()
        if variant == "baseline":
            baseline = StudentKPBaseline().fit(train)
            metric = evaluate_answer_baseline(train, test)
            val_metric = evaluate_answer_baseline(train, val)
            test_predictions = baseline.predict(test)
            # 未见学生/KP用平滑先验预测答题；导出诊断时显式留空，避免假证据覆盖。
            kp_predictions = {raw: {str(kp): baseline.mastery(sid, kp) if (sid, kp) in baseline.counts else None
                                    for kp in kps} for sid, raw in raw_students.items()}
            _write_json(target / "train_counts.json", [{"student_id": raw_students[sid], "kp_id": kp,
                        "correct_count": counts[0], "attempt_count": counts[1]} for (sid, kp), counts in sorted(baseline.counts.items())])
            best_epoch = None
        else:
            random.seed(seed)
            np.random.seed(seed)
            torch.manual_seed(seed)
            model = CognitiveDiagnosisModel(num_students=max(raw_students), num_kp=num_kp,
                        embed_dim=embed_dim, adjacency_matrix=graph, dropout=dropout,
                        use_knowledge_attention=variant == "graph", num_questions=max(raw_questions),
                        question_aggregation="geometric")
            best_epoch = _train(model, train, val, target, seed=seed, epochs=epochs, batch_size=batch_size,
                                lr=lr, patience=patience)
            metric, test_predictions = _evaluate(model, test, batch_size)
            val_metric, _ = _evaluate(model, val, batch_size)
            trained_kps = {int(kp) for ids, mask in zip(train[1], train[2]) for kp in ids[mask > 0]}
            kp_predictions = {raw: {str(kp): float(value) if kp in trained_kps else None
                                    for kp, value in zip(kps, model.get_student_mastery(sid, kps))}
                              for sid, raw in raw_students.items()}
        _write_json(target / "student_kp_predictions.json", {"model_version": variant + "-answer-comparison",
                    "evidence_version": fingerprint, "prediction_basis": "training split only",
                    "diagnosis_effectiveness_verified": False, "predictions": kp_predictions})
        _write_json(target / "test_answer_predictions.json", [{"student_id": raw_students[int(sid)],
                    "question_id": raw_questions[int(qid)], "prediction": float(pred), "correct": int(label)}
                    for sid, qid, pred, label in zip(test[0], test[4], test_predictions, test[3])])
        result = {"test": metric, "validation": val_metric, "best_epoch": best_epoch,
                  "selection": "fixed_train_only_baseline" if variant == "baseline" else "minimum_val_answer_bce"}
        _write_json(target / "metrics.json", result)
        results[variant] = result
    report = {"evaluation_task": "answer_prediction", "knowledge_point_diagnosis_status": "未验证",
              "teaching_effectiveness_verified": False, "split": manifest, "variants": results,
              "training": {"epochs": epochs, "batch_size": batch_size, "embed_dim": embed_dim,
                           "lr": lr, "dropout": dropout, "patience": patience, "device": "cpu"},
              "graph_sha256": hashlib.sha256(graph.tobytes()).hexdigest() if "graph" in variants else None,
              "note": "相同train/val/test上比较作答预测；测试集未用于选模。不能据此宣称真实知识点诊断准确率或教学效果。"}
    _write_json(directory / "comparison.json", report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="固定split/seed比较作答预测基线及图注意力消融")
    parser.add_argument("--data", required=True, help="独立输入CSV")
    parser.add_argument("--outputdir", required=True, help="独立产物目录，禁止覆盖既有比较产物")
    parser.add_argument("--variants", nargs="+", choices=("baseline", "no_graph", "graph"), default=["baseline", "no_graph", "graph"])
    parser.add_argument("--num-kp", type=int, default=65)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--epochs", type=int, default=20)
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument("--embed-dim", type=int, default=16)
    parser.add_argument("--lr", type=float, default=.001)
    parser.add_argument("--dropout", type=float, default=.1)
    parser.add_argument("--patience", type=int, default=5)
    parser.add_argument("--val-ratio", type=float, default=.15)
    parser.add_argument("--test-ratio", type=float, default=.15)
    parser.add_argument("--graph-json", help="自定义(num_kp+1)邻接矩阵JSON")
    parser.add_argument("--source-type", choices=("unverified", "synthetic", "real_exam"), default="unverified")
    args = parser.parse_args(argv)
    old_threads = torch.get_num_threads()
    try:
        torch.set_num_threads(1)
        report = run_comparison(**vars(args))
    except (OSError, ValueError) as error:
        parser.error(str(error))
    finally:
        torch.set_num_threads(old_threads)
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
