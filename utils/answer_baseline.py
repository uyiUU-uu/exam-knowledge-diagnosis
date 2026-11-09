"""只使用训练集的学生-KP正确率基线；不代表知识点诊断或教学效果。"""
from collections import defaultdict
import math

import numpy as np
from .metrics import compute_auc, compute_accuracy, compute_rmse


def answer_metrics(predictions, labels):
    """统一答题预测指标：AUC 对相同预测值给予 0.5，单类测试集返回 null。"""
    predictions, labels = np.asarray(predictions, dtype=float), np.asarray(labels, dtype=float)
    if predictions.ndim != 1 or labels.ndim != 1 or len(predictions) != len(labels):
        raise ValueError("预测和标签必须为等长一维数组")
    if (not np.isfinite(predictions).all() or not np.isfinite(labels).all()
            or ((predictions < 0) | (predictions > 1)).any() or not np.isin(labels, [0, 1]).all()):
        raise ValueError("预测必须在0~1，答题标签必须为0/1")
    n = len(labels)
    if not n:
        return {"samples": 0, "auc": None, "accuracy": None, "rmse": None}
    # 与业务模型统一指标口径；单类数据的AUC没有定义，不伪装为可验证结果。
    auc = compute_auc(predictions, labels) if 0 < labels.sum() < n else None
    return {"samples": n, "auc": auc,
            "accuracy": compute_accuracy(predictions, labels),
            "rmse": compute_rmse(predictions, labels)}


def _validate_split(split):
    if len(split) < 4:
        raise ValueError("训练/测试数据至少包含student_ids、kp_ids、kp_masks、labels")
    students, kps, masks, labels = (np.asarray(value) for value in split[:4])
    if (students.ndim != 1 or labels.ndim != 1 or kps.ndim != 2 or masks.shape != kps.shape
            or not (len(students) == len(kps) == len(labels))):
        raise ValueError("答题数据形状不匹配")
    if (not np.isfinite(students).all() or not np.isfinite(kps).all() or not np.isfinite(masks).all()
            or not np.isin(labels, [0, 1]).all() or not np.isin(masks, [0, 1]).all()
            or (students <= 0).any() or (students != students.astype(int)).any()
            or ((kps <= 0) & (masks > 0)).any() or (kps != kps.astype(int)).any()
            or (masks.sum(axis=1) == 0).any()):
        raise ValueError("学生、知识点、mask及0/1标签必须有效")
    return students, kps, masks, labels


class StudentKPBaseline:
    """Beta(alpha,beta) 平滑；未见学生/KP使用先验，不读取验证或测试标签。"""
    def __init__(self, alpha=1., beta=1., aggregation="geometric"):
        if not (math.isfinite(alpha) and math.isfinite(beta) and alpha > 0 and beta > 0):
            raise ValueError("平滑参数必须是正的有限数值")
        if aggregation not in ("mean", "geometric"):
            raise ValueError("聚合方式必须为mean或geometric")
        self.alpha, self.beta, self.aggregation = alpha, beta, aggregation
        self.counts = {}
        self.train_samples = 0

    def fit(self, train):
        students, kps, masks, labels = _validate_split(train)
        counts = defaultdict(lambda: [0., 0])
        for sid, ids, mask, correct in zip(students, kps, masks, labels):
            for kp in set(int(k) for k in ids[mask > 0]):
                entry = counts[(int(sid), kp)]
                entry[0] += float(correct)
                entry[1] += 1
        self.counts = dict(counts)
        self.train_samples = len(students)
        return self

    def mastery(self, student, kp):
        successes, count = self.counts.get((int(student), int(kp)), (0., 0))
        return (successes + self.alpha) / (count + self.alpha + self.beta)

    def predict(self, split):
        students, kps, masks, _ = _validate_split(split)
        predictions = []
        for sid, ids, mask in zip(students, kps, masks):
            values = [self.mastery(sid, kp) for kp in ids[mask > 0]]
            predictions.append(float(np.mean(values)) if self.aggregation == "mean" else
                               float(np.exp(np.mean(np.log(values)))))
        return np.asarray(predictions, dtype=float)


def evaluate_answer_baseline(train, test, *, alpha=1., beta=1., aggregation="geometric"):
    baseline = StudentKPBaseline(alpha, beta, aggregation).fit(train)
    prediction = baseline.predict(test)
    students, kps, masks, labels = _validate_split(test)
    missing = sum((int(sid), int(kp)) not in baseline.counts
                  for sid, ids, mask in zip(students, kps, masks) for kp in ids[mask > 0])
    return {**answer_metrics(prediction, labels), "evaluation_task": "answer_prediction",
            "baseline": "student_kp_beta_smoothed", "train_samples": baseline.train_samples,
            "unseen_student_kp_pairs": missing, "diagnosis_evaluated": False,
            "smoothing": {"alpha": alpha, "beta": beta}, "aggregation": aggregation}
