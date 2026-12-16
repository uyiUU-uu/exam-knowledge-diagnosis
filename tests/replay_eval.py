"""推荐排序的合成数据回放。运行 python -m tests.replay_eval 输出 JSON。

沿用原离线回放的 70/30 留出、先验平滑与随机对照。演示卷仅 80 道题，
无法计算每个学生、知识点至少 6 次作答的折半相关，故用项目生成器另造
测试题与作答，整个过程在内存完成。结果仅用于排序回归测试。
"""
import json
import random
import statistics
from collections import defaultdict
from datetime import datetime, timezone
from math import comb
from pathlib import Path
from unittest.mock import patch

import numpy as np

from data import generate_realistic_data as demo
from utils import item_stats, recommender

QUESTIONS = 300
TRAIN_RATIO = .70
PRIOR_STRENGTH = 4


def _synthetic_rows(kg, seed):
    """测试结束后恢复生成器使用的两个随机数流。"""
    py_state, np_state = random.getstate(), np.random.get_state()
    try:
        random.seed(seed)
        np.random.seed(seed)
        questions = demo.generate_question_bank(kg, QUESTIONS)
        profiles = demo.generate_student_profiles(kg, demo.NUM_STUDENTS)
        frame = demo.generate_answer_records(kg, questions, profiles, QUESTIONS)
    finally:
        random.setstate(py_state)
        np.random.set_state(np_state)
    rows = defaultdict(list)
    for sid, _, kps, correct in frame.itertuples(index=False, name=None):
        rows[sid].append((json.loads(kps), correct))
    return rows


def _by_kp(rows):
    attempts = defaultdict(list)
    for kps, correct in rows:
        for kp in kps:
            attempts[kp].append(correct)
    return attempts


def _reliability(students, seed):
    rng = random.Random(seed)
    left, right = [], []
    for rows in students.values():
        for attempts in _by_kp(rows).values():
            if len(attempts) >= 6:
                rng.shuffle(attempts)
                half = len(attempts) // 2
                left.append(statistics.mean(attempts[:half]))
                right.append(statistics.mean(attempts[half:]))
    # 三题正确率低于 40% 等价于最多答对一题。
    noise = {f"true_acc_{p:.2f}": round(sum(comb(3, i) * p**i * (1-p)**(3-i)
                                           for i in (0, 1)), 4)
             for p in (.30, .46, .60, .75)}
    return {"pools": len(left), "split_half_r": round(statistics.correlation(left, right), 4),
            "label_noise_floor": noise,
            "verdict": "少量留出题的二值薄弱标签易受抽样影响，回放比较正确率差值。"}


def run(k=10, seed=42):
    """比较同一批留出题上，各策略前 K 题与全体留出题之间的正确率差。"""
    kg = demo.build_knowledge_graph()
    students = _synthetic_rows(kg, seed)
    cut = int(QUESTIONS * TRAIN_RATIO)
    if not 0 < k <= QUESTIONS - cut:
        raise ValueError("K 必须在留出题量范围内")
    # 所有学生使用同一份试卷，按相同题号划分，留出题不进入群体先验。
    indices = list(range(QUESTIONS))
    random.Random(seed).shuffle(indices)
    train = {sid: [rows[i] for i in indices[:cut]] for sid, rows in students.items()}
    prior = _by_kp(row for subset in train.values() for row in subset)
    stats = {kp: {"acc": statistics.mean(v), "n": len(v)} for kp, v in prior.items()}
    overall = statistics.mean(c for subset in train.values() for _, c in subset)

    policy_file = Path(__file__).resolve().parents[1] / "data" / "policy_config.json"
    config = json.loads(policy_file.read_text(encoding="utf-8"))
    with patch.object(recommender, "policy_config", return_value=config):
        weights = {name: recommender.weights_for(name) for name in ("rule_baseline", "weighted_v1")}
    gains = defaultdict(list)
    # 仅替换历史正确率来源。策略权重、就绪度与知识点评分由产品代码计算。
    with patch.object(item_stats, "kp_accuracy", return_value=stats):
        for sid, rows in students.items():
            attempts = _by_kp(train[sid])
            mastery = {}
            for kp in kg.nodes:
                base = stats[kp]["acc"] if kp in stats else overall
                v = attempts[kp]
                mastery[kp] = round((sum(v) + PRIOR_STRENGTH * base) / (len(v) + PRIOR_STRENGTH), 4)
            hold = [rows[i] for i in indices[cut:]]
            baseline = statistics.mean(c for _, c in hold)
            sample = random.Random(seed + sid).sample(hold, k)
            gains["random_baseline"].append(baseline - statistics.mean(c for _, c in sample))
            for name, w in weights.items():
                scores = {kp: recommender.score_pair(
                    kp, None, m, recommender.readiness_of(kg, kp, mastery), w)["score"]
                    for kp, m in mastery.items()}
                # 多知识点题取各知识点得分均值，排序时不使用留出题对错。
                ranked = sorted(hold, key=lambda row: sum(scores[x] for x in row[0]) / len(row[0]),
                                reverse=True)
                gains[name].append(baseline - statistics.mean(c for _, c in ranked[:k]))
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": "synthetic", "students_available": len(students), "questions": QUESTIONS,
        "k": k, "seed": seed, "train_ratio": TRAIN_RATIO,
        "label_reliability": _reliability(students, seed),
        "policies": {name: {"evaluated_students": len(v),
                            "targeting_gain": round(statistics.mean(v), 4)}
                     for name, v in gains.items()},
        "caveat": "仅验证合成试卷上的排序。目标聚焦度为留出题正确率减去前 K 题正确率，不能据此推断真实教学效果。",
    }


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=2))
