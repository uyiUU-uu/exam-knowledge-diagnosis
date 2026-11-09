"""
诊断增强模块（阶段二 · A 轨）
================================
在现有诊断基础上补充四个"跑通流程"的能力（均面向小样本，只作描述性输出）：

1. build_profile     多维能力画像：掌握度(含 dropout 置信区间) + 正确率 + 答题速度 + 稳定性
2. explain_kp        诊断可解释性：为什么某个知识点掌握度低（错因 + 前置依赖 + 做题记录）
3. detect_anomalies  数据治理：全对 / 全错 / 随机作答 异常记录检测
4. mastery_delta     处方前后掌握度差值（描述性，不下因果结论）

说明：以上输出均基于现有数据，样本量不足时不报告统计显著性，
调用方应如实标注「证据有限 / 仅流程演示」。
"""

from typing import Dict, List


# ==================== 1. 多维能力画像 ====================

def _stability(p_correct: float) -> float:
    """稳定性：正确率越接近 0.5（忽对忽错）越不稳定，越接近 0/1（全错/全对）越稳定。返回 0~1。"""
    return round(2 * abs(p_correct - 0.5), 4)


def build_profile(tracker, model, kg, device, student_id: int,
                  all_kp_ids: List[int], mc_samples: int = 20,
                  model_student_id=None) -> Dict:
    """多维能力画像：掌握度(含置信区间) + 正确率 + 答题速度 + 稳定性"""
    # 1. 掌握度点估计 + dropout 蒙特卡洛置信区间
    mean, std = model.get_student_mastery_uncertainty(
        student_id if model_student_id is None else model_student_id, all_kp_ids, device, n_samples=mc_samples)

    # 2. 该学生的做题记录
    recs = [r for r in tracker.data["records"] if r["student_id"] == student_id]

    # 3. 总正确率 + 平均答题速度
    total = len(recs)
    accuracy = round(sum(r["correct"] for r in recs) / total, 4) if total else None
    durations = [r["duration_sec"] for r in recs if r["duration_sec"] > 0]
    avg_duration = round(sum(durations) / len(durations), 1) if durations else None

    # 4. 分知识点：正确率 / 稳定性 / 作答次数
    per_kp: Dict[int, Dict] = {}
    for r in recs:
        for kp_id in r["kp_ids"]:
            per_kp.setdefault(kp_id, []).append(r["correct"])
    per_kp_stats = {}
    for kp_id, results in per_kp.items():
        k = len(results)
        c = sum(results)
        p = c / k
        per_kp_stats[str(kp_id)] = {
            "kp_name": kg.get_kp_name(kp_id),
            "mastery": round(float(mean[all_kp_ids.index(kp_id)]), 4)
            if kp_id in all_kp_ids else None,
            "mastery_std": round(float(std[all_kp_ids.index(kp_id)]), 4)
            if kp_id in all_kp_ids else None,
            "attempts": k,
            "correct": c,
            "accuracy": round(p, 4),
            "stability": _stability(p),
        }

    return {
        "student_id": student_id,
        "note": "样本量有限，mastery_std 为 dropout 蒙特卡洛不确定性（越大越不可信），仅供描述性参考",
        "overall": {
            "answer_count": total,
            "accuracy": accuracy,
            "avg_duration_sec": avg_duration,
        },
        "mastery_uncertainty": [
            {
                "kp_id": kp_id,
                "kp_name": kg.get_kp_name(kp_id),
                "mastery": round(float(mean[i]), 4),
                "std": round(float(std[i]), 4),
                "ci95_lower": round(max(0.0, float(mean[i]) - 1.96 * float(std[i])), 4),
                "ci95_upper": round(min(1.0, float(mean[i]) + 1.96 * float(std[i])), 4),
            }
            for i, kp_id in enumerate(all_kp_ids)
        ],
        "per_kp_stats": per_kp_stats,
    }


# ==================== 2. 诊断可解释性 ====================

def explain_kp(tracker, kg, mastery_map: Dict[int, float], student_id: int,
               kp_id: int) -> Dict:
    """解释：为什么该知识点掌握度低（错因 + 前置依赖 + 做题记录）"""
    from utils.error_patterns import get_error_patterns

    mastery = mastery_map.get(kp_id)
    reasons: List[str] = []

    # 1. 做题记录
    recs = [r for r in tracker.data["records"]
            if r["student_id"] == student_id and kp_id in r["kp_ids"]]
    if recs:
        correct = sum(r["correct"] for r in recs)
        reasons.append(f"你在这个知识点上做过 {len(recs)} 道题，答对 {correct} 道（正确率 {correct/len(recs):.0%}）")
    else:
        reasons.append("你还没有在这个知识点上做过练习，掌握度主要来自考试诊断")

    # 2. 常见错因（预置错误模式库）
    errs = get_error_patterns(kp_id)["errors"]
    if errs:
        reasons.append("常见错因：" + "、".join(e["name"] for e in errs[:3]))

    # 3. 前置依赖薄弱（根因）
    weak_prereqs = [
        kg.get_kp_name(p) for p in kg.nodes[kp_id].prerequisites
        if mastery_map.get(p, 1.0) < 0.4
    ]
    if weak_prereqs:
        reasons.append("前置知识未掌握：" + "、".join(weak_prereqs) + "（建议先补这些）")

    return {
        "student_id": student_id,
        "kp_id": kp_id,
        "kp_name": kg.get_kp_name(kp_id),
        "mastery": round(mastery, 4) if mastery is not None else None,
        "explanation": "；".join(reasons) + "。",
        "note": "解释基于预置错因与前置依赖，非模型内部归因，仅供教学参考",
    }


# ==================== 3. 数据治理 ====================

def detect_anomalies(records: List[Dict]) -> Dict:
    """异常检测：全对 / 全错 / 随机作答（交替 0/1）"""
    by_student: Dict[int, List[int]] = {}
    for r in records:
        by_student.setdefault(r["student_id"], []).append(r["correct"])

    flagged: List[Dict] = []
    for sid, results in by_student.items():
        total = len(results)
        correct = sum(results)
        # 全对 / 全错
        if total >= 10 and correct in (0, total):
            flagged.append({
                "student_id": sid, "answer_count": total, "correct": correct,
                "reason": "全对" if correct == total else "全错",
                "suspicion": "全部答对/答错，可能数据异常或该生未认真作答",
            })
        # 随机作答：相邻交替 0/1 过多
        flips = sum(1 for i in range(1, total) if results[i] != results[i - 1])
        if total >= 10 and flips >= total * 0.8:
            flagged.append({
                "student_id": sid, "answer_count": total, "correct": correct,
                "reason": "疑似随机作答",
                "suspicion": f"相邻对错交替 {flips}/{total-1} 次，接近随机，建议人工复核",
            })

    return {
        "total_students": len(by_student),
        "total_records": len(records),
        "flagged_count": len(flagged),
        "flagged": flagged,
        "note": "规则为演示口径（全对/全错/高交替），真实清洗需结合题面与教师判断",
    }


# ==================== 4. 处方前后掌握度差值 ====================

def mastery_delta(tracker, student_id: int) -> Dict:
    """最近两次诊断快照的掌握度差值（描述性，不下因果结论）"""
    snaps = [s for s in tracker.data["snapshots"] if s["student_id"] == student_id]
    if len(snaps) < 2:
        return {
            "student_id": student_id,
            "snapshot_count": len(snaps),
            "delta": None,
            "note": "诊断快照不足两次，无法计算前后差值（多做一次诊断/处方即可）",
        }
    snaps.sort(key=lambda s: s["timestamp"])
    prev, curr = snaps[-2], snaps[-1]
    delta = round(curr["avg_mastery"] - prev["avg_mastery"], 4)
    return {
        "student_id": student_id,
        "snapshot_count": len(snaps),
        "prev_avg_mastery": prev["avg_mastery"],
        "curr_avg_mastery": curr["avg_mastery"],
        "delta": delta,
        "note": "该差值为描述性统计（样本量不足，不代表处方因果有效），仅供趋势参考",
    }


if __name__ == "__main__":
    # 自检：纯逻辑部分（不依赖模型/图谱）
    print("稳定性 0%:", _stability(0.0), "| 50%:", _stability(0.5), "| 100%:", _stability(1.0))
    assert _stability(0.0) == 1.0 and _stability(0.5) == 0.0 and _stability(1.0) == 1.0

    fake_records = [
        {"student_id": 1, "question_id": "Q1", "kp_ids": [1], "correct": 1, "duration_sec": 30},
        {"student_id": 1, "question_id": "Q2", "kp_ids": [1], "correct": 1, "duration_sec": 40},
        {"student_id": 2, "question_id": "Q3", "kp_ids": [2], "correct": 0, "duration_sec": 10},
        {"student_id": 2, "question_id": "Q4", "kp_ids": [2], "correct": 1, "duration_sec": 20},
    ]
    print("异常检测:", detect_anomalies(fake_records)["total_records"], "条记录")
    print("[自检] 增强模块逻辑正常")
