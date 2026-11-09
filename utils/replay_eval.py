"""
离线回放评估（替代 A/B 框架）
================================
方案把"在线 A/B 分流平台"降级为「离线回放 + 单群体灰度前后对照」，理由是
252 名学生、班数极少，学生级分流没有统计功效；同时项目**没有曝光日志**
（本次已补，但从零开始积累），没有曝光就无法构造无偏的在线实验。

本模块用历史行为做**可复现的离线回放**，输出三类证据：

1. **弱项召回率@K**（主指标，非循环）
   把每个学生的作答记录做**题目级 70/30 留出**：
   - 70% 训练部分 → 估计掌握度 → 驱动推荐策略
   - 30% 留出部分 → **独立**判定该生真实薄弱 KP（正确率 < 0.4 且 ≥2 题）
   然后看推荐覆盖了多少真实薄弱 KP。ground truth 与策略输入不同源，避免自证。

2. **难度校准**（reward@K 与基线的偏离）
   推荐集在留出部分的真实正确率 vs 该生在留出部分的整体正确率：
   远高于基线 = 推得太易（无练习价值）；远低于 = 太难（挫败）。

3. **结构合规性**
   前置顺序违规率（目标 0）、同 KP 连排上限、KP 多样性、相对难度带内占比。
   这些是方案明确承诺的硬约束，必须逐项为 0/达标。

**关于 IPS/DR 的坦白**：方案提到"用 IPS/DR 做 off-policy 评估"。本项目历史数据
是**统一施测**（800 题对所有学生都出现过），不存在有差异的曝光策略，因此
倾向性 π₀ 恒为均匀分布 —— 此时 SNIPS 退化为"推荐集的朴素平均回报"，
**不具备选择偏差校正能力**。真实的 IPS/DR 需要曝光日志积累出非均匀曝光后
才可实施。本模块因此如实报告"回放估计"，不下因果结论。

**关于标签信度（关键，决定了哪些指标能读）**
首版实现用"留出集里该 KP 正确率 < 0.4 且 ≥3 题"作为"真实薄弱"的二值标签，
算出的弱项召回/精确率显示策略 ≈ 随机。深入诊断后发现**问题在标签本身**：

    (学生,KP) 折半信度 r = 0.268 → Spearman-Brown 校正 = 0.423（信度上限）
    真实正确率 0.46 的学生，3 题里 ≤1 题对的概率 = 56.0%
    真实正确率 0.60 的学生，同样被判"薄弱"的概率 = 35.2%

即：留出题只有 3 道时，二值"薄弱"标签几乎不区分 46% 与 60% 的学生，
其噪声底远大于策略间差异。因此**弱项召回/精确只作参考，不作为主判据**。
主判据改为**配对的目标聚焦度**：

    targeting = 该生基线正确率 − 推荐集正确率      （正 = 确实推到了他答不对的方向）
    随机对照 = 同一留出集、同一 K 的随机取题，算同一个量
    策略相对优势 = random_targeting − policy_targeting

这个量是配对的、连续的，噪声在 252 名学生上被平均掉，因此可读。

对外接口：
- run(policies, student_ids, k, seed) -> dict        全量回放
- label_reliability() -> dict                         标签信度诊断（可复现）
- to_markdown(report) -> str                          人读报告
- 直接运行本模块 = CLI，落盘 data/replay_eval_report.{json,md}
"""

import csv
import json
import os
import random
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime
from typing import Dict, List, Optional, Tuple

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from knowledge_graph.kg_builder import KnowledgeGraph            # noqa: E402
from utils import item_stats                                      # noqa: E402
from utils import recommender as R                                # noqa: E402
from utils.question_bank import QUESTIONS                         # noqa: E402

_DATA_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
_REPORT_JSON = os.path.join(_DATA_DIR, "replay_eval_report.json")
_REPORT_MD = os.path.join(_DATA_DIR, "replay_eval_report.md")

TRAIN_RATIO = 0.70
WEAK_THRESHOLD = 0.40
MIN_HOLDOUT_ITEMS = 3        # 留出集里至少几道题才敢判"该 KP 薄弱"（2 题太噪）
PRIOR_STRENGTH = 4.0


# ==================== 数据 ====================

def load_students() -> Dict[str, List[Tuple[str, List[int], int]]]:
    """{student_id: [(question_id, kp_ids, correct), ...]}"""
    out: Dict[str, List[Tuple[str, List[int], int]]] = defaultdict(list)
    for sid, qid, kps, correct in item_stats._rows_with_sid():     # noqa: SLF001
        out[sid].append((qid, kps, correct))
    return dict(out)


def _holdout_split(rows, seed: int) -> Tuple[list, list]:
    rnd = random.Random(seed)
    idx = list(range(len(rows)))
    rnd.shuffle(idx)
    cut = max(1, int(len(idx) * TRAIN_RATIO))
    train = [rows[i] for i in idx[:cut]]
    hold = [rows[i] for i in idx[cut:]]
    if not hold:                # 记录太少时至少留一条
        hold = train[-1:]
        train = train[:-1]
    return train, hold


def _mastery_from(rows) -> Dict[int, float]:
    """由给定记录估计掌握度（与 item_stats.student_mastery_proxy 同口径）。"""
    stats: Dict[int, List[int]] = {}
    for _qid, kps, correct in rows:
        for kp in kps:
            slot = stats.setdefault(kp, [0, 0])
            slot[0] += correct
            slot[1] += 1
    prior = item_stats.kp_accuracy()
    g = item_stats.global_accuracy()
    out: Dict[int, float] = {}
    for kp in range(1, 66):
        kp_acc = (prior.get(kp) or {}).get("acc")
        base = kp_acc if kp_acc is not None else g
        c, n = stats.get(kp, [0, 0])
        out[kp] = round((c + PRIOR_STRENGTH * base) / (n + PRIOR_STRENGTH), 4)
    return out


def _true_weak_kps(hold_rows) -> set:
    """留出集判定的真实薄弱 KP（独立于策略输入）。"""
    st: Dict[int, List[int]] = {}
    for _qid, kps, correct in hold_rows:
        for kp in kps:
            slot = st.setdefault(kp, [0, 0])
            slot[0] += correct
            slot[1] += 1
    return {kp for kp, (c, n) in st.items()
            if n >= MIN_HOLDOUT_ITEMS and (c / n) < WEAK_THRESHOLD}


# ==================== 标签信度诊断 ====================

def label_reliability(min_responses: int = 6, seed: int = 7) -> Dict:
    """(学生,KP) 掌握度标签的信度上限（折半信度 → Spearman-Brown 校正）。

    这是解释所有"弱项召回/精确"指标的钥匙：标签本身信度只有 ~0.42 时，
    任何模型都不可能在该标签上做出高 AUC —— 阈值化后的差异会被噪声淹没。
    """
    students = load_students()
    pools: List[List[int]] = []
    for _sid, rs in students.items():
        bykp: Dict[int, List[int]] = defaultdict(list)
        for _qid, kps, c in rs:
            for kp in kps:
                bykp[kp].append(c)
        for v in bykp.values():
            if len(v) >= min_responses:
                pools.append(v)

    rnd = random.Random(seed)
    left, right = [], []
    for v in pools:
        w = v[:]
        rnd.shuffle(w)
        h = len(w) // 2
        left.append(sum(w[:h]) / h)
        right.append(sum(w[h:]) / len(w[h:]))

    def pearson(x, y):
        if len(x) < 3:
            return None
        mx, my = statistics.mean(x), statistics.mean(y)
        sx = sum((u - mx) ** 2 for u in x) ** 0.5
        sy = sum((v - my) ** 2 for v in y) ** 0.5
        if sx == 0 or sy == 0:
            return None
        return sum((u - mx) * (v - my) for u, v in zip(x, y)) / (sx * sy)

    r = pearson(left, right)
    from math import comb

    def p_weak(p, n=MIN_HOLDOUT_ITEMS):
        return round(sum(comb(n, i) * p ** i * (1 - p) ** (n - i)
                         for i in range(0, 2)), 4)

    return {
        "pools": len(pools),
        "split_half_r": round(r, 4) if r is not None else None,
        "spearman_brown": round(2 * r / (1 + r), 4) if r else None,
        "label_noise_floor": {f"true_acc_{p:.2f}": p_weak(p)
                              for p in (0.30, 0.46, 0.60, 0.75)},
        "verdict": ("留出标签噪声底高于策略间差异，弱项召回/精确仅作参考，"
                    "主判据用配对目标聚焦度"),
    }


# ==================== 单学生回放 ====================

def eval_student(kg: KnowledgeGraph, sid: str, rows, k: int, policy: str,
                 seed: int) -> Optional[Dict]:
    if len(rows) < 6:
        return None

    train, hold = _holdout_split(rows, seed)
    mastery = _mastery_from(train)
    truth = _true_weak_kps(hold)
    if not truth:
        return None

    w = R.weights_for(policy)

    # ---- A. 内容池（99 道可作答题）上的结构合规性 ----
    profile = {"wrong_keys": set(), "answered_keys": set(), "exposed_keys": set(),
               "kp_progress": {}}
    content_rec = R.recommend(sid, mastery, kg, limit=k, policy=policy,
                              profile=profile)
    chk = R.check_constraints(content_rec, kg)
    content_kps = [it["kp_id"] for it in content_rec["items"]]
    band_hit = sum(1 for it in content_rec["items"]
                   if item_stats.relative_band(it["kp_id"], mastery[it["kp_id"]])[0]
                   <= it["p_hat"]
                   <= item_stats.relative_band(it["kp_id"], mastery[it["kp_id"]])[1])

    # ---- B. 行为池（800 题，有真实结果）上的回放估计 ----
    hold_pool = [(qid, kps, c) for qid, kps, c in hold]
    weak_prio = sorted(mastery, key=lambda kp: mastery[kp])

    # 目标策略：对"留出集里出现过的题"按同一公式打分取 top-K
    ranked = []
    for qid, kps, _c in hold_pool:
        kp = kps[0] if kps else 0
        if kp not in kg.nodes:
            continue
        sc = R.score_pair(kp, None, mastery.get(kp),
                          R.readiness_of(kg, kp, mastery), w)
        ranked.append((sc["score"], qid, kp))
    ranked.sort(key=lambda x: -x[0])
    top = ranked[:k]

    reward_top = [c for qid, kps, c in hold_pool
                  if qid in {t[1] for t in top}]
    policy_reward = (sum(reward_top) / len(reward_top)) if reward_top else None

    # 基线：随机 K（同一留出池，固定种子可复现）
    rnd = random.Random(seed + 977)
    rand_ids = {q for q, _k, _c in rnd.sample(hold_pool, min(k, len(hold_pool)))}
    reward_rand = [c for qid, _k, c in hold_pool if qid in rand_ids]
    rand_reward = (sum(reward_rand) / len(reward_rand)) if reward_rand else None

    # 基线：该生留出集整体正确率（= 历史（记录）策略下的表现）
    base_reward = sum(c for _q, _k, c in hold_pool) / len(hold_pool)

    rec_kp_set = set(content_kps)

    # 随机基线：从内容池随机取 k 道，同样算弱项召回（否则召回率无从解读）
    rnd2 = random.Random(seed + 131)
    rand_items = rnd2.sample(QUESTIONS, min(k, len(QUESTIONS)))
    rand_kp_set = {int(q["kp_id"]) for q in rand_items}

    return {
        "student_id": sid,
        "holdout_items": len(hold_pool),
        "true_weak_kp_count": len(truth),
        "recommended_kp_count": len(rec_kp_set),
        "weak_recall": round(len(rec_kp_set & truth) / len(truth), 4),
        "weak_precision": round(len(rec_kp_set & truth) / len(rec_kp_set), 4)
        if rec_kp_set else 0.0,
        "random_weak_recall": round(len(rand_kp_set & truth) / len(truth), 4),
        "random_weak_precision": round(len(rand_kp_set & truth) / len(rand_kp_set), 4)
        if rand_kp_set else 0.0,
        "prereq_ok": chk["prereq_ok"],
        "prereq_violations": len(chk["prereq_violations"]),
        "max_same_kp_run": chk["max_same_kp_run"],
        "band_hit_ratio": round(band_hit / len(content_rec["items"]), 4)
        if content_rec["items"] else 0.0,
        "policy_reward_at_k": policy_reward,
        "random_reward_at_k": rand_reward,
        "baseline_reward": round(base_reward, 4),
        "difficulty_dist": dict(Counter(it["difficulty"]
                                        for it in content_rec["items"])),
    }


# ==================== 全量回放 ====================

def _agg(vals) -> Optional[float]:
    vals = [v for v in vals if v is not None]
    return round(statistics.mean(vals), 4) if vals else None


def run(policies: Optional[List[str]] = None, student_ids: Optional[List[str]] = None,
        k: int = 10, seed: int = 42, max_students: Optional[int] = None) -> Dict:
    kg = KnowledgeGraph()
    kg.build_graph()

    students = load_students()
    ids = student_ids or sorted(students, key=lambda s: int(s) if s.isdigit() else 0)
    if max_students:
        ids = ids[:max_students]

    policies = policies or ["random_baseline", "rule_baseline", "weighted_v1"]
    results: Dict[str, Dict] = {}

    for pol in policies:
        per = []
        for sid in ids:
            if pol == "random_baseline":
                r = eval_student(kg, sid, students[sid], k, "rule_baseline", seed)
                if r:
                    r["policy_reward_at_k"] = r["random_reward_at_k"]
                    r["weak_recall"] = r["random_weak_recall"]
                    r["weak_precision"] = r["random_weak_precision"]
                    per.append(r)
                continue
            r = eval_student(kg, sid, students[sid], k, pol, seed)
            if r:
                per.append(r)

        results[pol] = {
            "policy_label": (R.policy_config()["policies"].get(pol) or {}).get(
                "label", pol),
            "evaluated_students": len(per),
            "weak_recall_at_k": _agg([r["weak_recall"] for r in per]),
            "weak_precision_at_k": _agg([r["weak_precision"] for r in per]),
            "prereq_violation_rate": round(
                sum(r["prereq_violations"] for r in per)
                / max(1, sum(r["recommended_kp_count"] for r in per)), 4),
            "prereq_clean_students": sum(1 for r in per if r["prereq_ok"]),
            "max_same_kp_run": max((r["max_same_kp_run"] for r in per), default=0),
            "same_kp_run_dist": dict(Counter(r["max_same_kp_run"] for r in per)),
            "same_kp_run_ok_students": sum(
                1 for r in per if r["max_same_kp_run"] <= 2),
            "band_hit_ratio": _agg([r["band_hit_ratio"] for r in per]),
            "policy_reward_at_k": _agg([r["policy_reward_at_k"] for r in per]),
            "baseline_reward": _agg([r["baseline_reward"] for r in per]),
            "avg_true_weak_kp": _agg([float(r["true_weak_kp_count"]) for r in per]),
            # 主判据：配对的目标聚焦度（正 = 推荐集比该生平均水平更薄弱）
            "targeting_gain": _agg([
                None if (r["policy_reward_at_k"] is None) else
                r["baseline_reward"] - r["policy_reward_at_k"] for r in per]),
            "random_targeting_gain": _agg([
                None if (r["random_reward_at_k"] is None) else
                r["baseline_reward"] - r["random_reward_at_k"] for r in per]),
            "students_policy_more_targeted": sum(
                1 for r in per if r["policy_reward_at_k"] is not None
                and r["policy_reward_at_k"] < r["random_reward_at_k"]),
            "students_evaluated_for_targeting": sum(
                1 for r in per if r["policy_reward_at_k"] is not None),
            "difficulty_dist": dict(sum(
                (Counter(r["difficulty_dist"]) for r in per), Counter())),
        }

    # 策略相对随机的聚焦优势（百分点）
    rand_gain = (results.get("random_baseline") or {}).get("random_targeting_gain")
    for pol, d in results.items():
        if d["targeting_gain"] is not None and rand_gain is not None:
            d["targeting_edge_vs_random"] = round(d["targeting_gain"] - rand_gain, 4)
        else:
            d["targeting_edge_vs_random"] = None

    # 随机基线不满足也谈不上"约束合规"，把结构类指标置空，避免读出误导结论
    if "random_baseline" in results:
        for key in ("prereq_violation_rate", "prereq_clean_students",
                    "max_same_kp_run", "same_kp_run_dist",
                    "same_kp_run_ok_students", "band_hit_ratio",
                    "difficulty_dist"):
            results["random_baseline"][key] = None

    # 难度校准偏离：推荐集正确率 - 该生基线正确率。
    # 语义：**负值表示更聚焦薄弱**（推荐到学生答不对的方向），正值表示推得偏易。
    # 这是诊断性指标，不是"越大越好"的质量分 —— 教育推荐的目标是 ΔMastery，
    # 单次回放无法观测到掌握度变化，故只作难度定位的诊断。
    for pol, d in results.items():
        if d["policy_reward_at_k"] is not None and d["baseline_reward"]:
            d["reward_delta_vs_baseline"] = round(
                d["policy_reward_at_k"] - d["baseline_reward"], 4)
        else:
            d["reward_delta_vs_baseline"] = None

    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "k": k,
        "seed": seed,
        "train_ratio": TRAIN_RATIO,
        "weak_threshold": WEAK_THRESHOLD,
        "min_holdout_items": MIN_HOLDOUT_ITEMS,
        "students_available": len(ids),
        "label_reliability": label_reliability(seed=seed),
        "policies": results,
        "caveat": ("历史数据为统一施测，曝光倾向性均匀，SNIPS 退化为推荐集平均回报，"
                   "不具选择偏差校正能力；本报告为回放估计，非因果结论。"),
    }


def _pct(v) -> str:
    return "—" if v is None else f"{v:.1%}"


def to_markdown(rep: Dict) -> str:
    rel = rep.get("label_reliability") or {}
    lines = [
        "# 推荐策略离线回放评估报告",
        "",
        f"- 生成时间：{rep['generated_at']}",
        f"- 展示位 K：{rep['k']}　随机种子：{rep['seed']}　"
        f"训练/留出：{int(rep['train_ratio'] * 100)}/{100 - int(rep['train_ratio'] * 100)}",
        f"- 参评学生：{rep['students_available']}",
        "",
        "## 先读这一段：标签信度决定了哪些指标能读",
        "",
        f"- (学生,KP) 折半信度 r = {rel.get('split_half_r')}　"
        f"→ Spearman-Brown 校正 = **{rel.get('spearman_brown')}（信度上限）**",
        f"- 留出题只有 {rep['min_holdout_items']} 道时，各种真实正确率被误判为"
        f"「薄弱」的概率：" +
        "，".join(f"{k.replace('true_acc_', '真值 ')} → {v:.1%}"
                  for k, v in (rel.get("label_noise_floor") or {}).items()),
        f"- 结论：**{rel.get('verdict')}**",
        "",
        "## 主判据：配对的目标聚焦度",
        "",
        "| 策略 | 推荐集正确率 | 该生基线正确率 | 目标聚焦度 | 相对随机优势 | 比随机更聚焦的学生数 |",
        "|---|---|---|---|---|---|",
    ]
    for pol, d in rep["policies"].items():
        n = (f"{d.get('students_policy_more_targeted')}/"
             f"{d.get('students_evaluated_for_targeting')}"
             if d.get("students_policy_more_targeted") is not None else "—")
        lines.append(
            f"| {pol}（{d['policy_label']}） | {_pct(d['policy_reward_at_k'])} | "
            f"{_pct(d['baseline_reward'])} | {_pct(d['targeting_gain'])} | "
            f"{_pct(d.get('targeting_edge_vs_random'))} | {n} |")
    lines += [
        "",
        "> 目标聚焦度 = 该生基线正确率 − 推荐集正确率，**正值表示推荐确实落在"
        "他答不对的方向**；负值表示推得偏易。它是配对量，噪声在全部参评学生上被平均。",
        "",
        "## 结构合规性（方案承诺的硬约束）",
        "",
        "| 策略 | 前置违规率 | 结构合规学生数 | 同KP连排达标 | 带内占比 |",
        "|---|---|---|---|---|",
    ]
    for pol, d in rep["policies"].items():
        run = "—" if d.get("same_kp_run_dist") is None else str(d["same_kp_run_dist"])
        pv = ("—" if d["prereq_violation_rate"] is None
              else f"{d['prereq_violation_rate']:.2%}")
        clean = ("—" if d.get("prereq_clean_students") is None
                 else f"{d['prereq_clean_students']}/{d['evaluated_students']}")
        lines.append(f"| {pol} | {pv} | {clean} | {run} | "
                     f"{_pct(d['band_hit_ratio'])} |")
    lines += [
        "",
        "前置违规率目标为 **0**（方案明确：先修必须排在后继之前，不可被多样性"
        "trade-off）。同 KP 连排一列给出「最长连排数 → 学生数」的分布；"
        "少量学生超过上限 2 的原因是**优先级取舍**：该 KP 是其余候选 KP 的祖先，"
        "找不到不可比的 KP 可插入，按「前置优先」原则保留长段而不破坏先修序。",
        "",
        "## 参考指标：弱项召回/精确（受上述标签信度限制，仅作参考）",
        "",
        "| 策略 | 弱项召回@K | 弱项精确@K | 该生真实薄弱 KP 均值 |",
        "|---|---|---|---|",
    ]
    for pol, d in rep["policies"].items():
        avg = d.get("avg_true_weak_kp")
        avg_txt = "—" if avg is None else f"{avg:.1f}"
        lines.append(f"| {pol} | {_pct(d['weak_recall_at_k'])} | "
                     f"{_pct(d['weak_precision_at_k'])} | {avg_txt} |")
    lines += [
        "",
        "## 难度分布（内容池推荐结果）",
        "",
        "| 策略 | 入门 | 进阶 | 挑战 |",
        "|---|---|---|---|",
    ]
    for pol, d in rep["policies"].items():
        dd = d["difficulty_dist"] or {}
        lines.append(f"| {pol} | {dd.get('入门', '—')} | {dd.get('进阶', '—')} | "
                     f"{dd.get('挑战', '—')} |")
    lines += [
        "",
        "## 口径说明与局限",
        "",
        f"- {rep['caveat']}",
        "- 弱项召回的 ground truth 来自**留出集**独立判定，与策略输入的训练集"
        "不同源，避免自证；但受上述信度上限限制，仅作参考。",
        "- 前置违规率目标为 0；带内占比为相对难度带 [p_max−0.15, p_max] 的命中比例。",
        "- 教育推荐的目标是掌握度增益（ΔMastery），单次回放观测不到，故本报告"
        "不给出「策略胜负」的因果结论，只报告可测结构指标与配对聚焦度。",
        "",
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    rep = run(k=10, seed=42)
    with open(_REPORT_JSON, "w", encoding="utf-8") as f:
        json.dump(rep, f, ensure_ascii=False, indent=1)
    md = to_markdown(rep)
    with open(_REPORT_MD, "w", encoding="utf-8") as f:
        f.write(md)

    print(f"[回放] 参评学生 {rep['students_available']} 人，K={rep['k']}，"
          f"种子 {rep['seed']}")
    rel = rep["label_reliability"]
    print(f"[回放] 标签信度上限（Spearman-Brown）= {rel['spearman_brown']}"
          f"  <- 弱项召回/精确仅作参考")
    print(f"\n{'策略':<18}{'推荐正确率':>11}{'基线':>8}{'目标聚焦度':>11}"
          f"{'vs随机':>9}{'比随机更聚焦':>13}")
    for pol, d in rep["policies"].items():
        n = f"{d.get('students_policy_more_targeted')}/{d.get('students_evaluated_for_targeting')}"
        print(f"{pol:<18}{_pct(d['policy_reward_at_k']):>11}"
              f"{_pct(d['baseline_reward']):>8}"
              f"{_pct(d['targeting_gain']):>11}"
              f"{_pct(d.get('targeting_edge_vs_random')):>9}{n:>13}")
    print(f"\n{'策略':<18}{'前置违规':>9}{'结构合规':>11}{'连排达标':>10}"
          f"{'带内占比':>9}")
    for pol, d in rep["policies"].items():
        pv = ("—" if d["prereq_violation_rate"] is None
              else f"{d['prereq_violation_rate']:.2%}")
        clean = ("—" if d.get("prereq_clean_students") is None
                 else f"{d['prereq_clean_students']}/{d['evaluated_students']}")
        ok = ("—" if d.get("same_kp_run_ok_students") is None
              else f"{d['same_kp_run_ok_students']}/{d['evaluated_students']}")
        print(f"{pol:<18}{pv:>9}{clean:>11}{ok:>10}"
              f"{_pct(d['band_hit_ratio']):>9}")
    print(f"\n[回放] 报告已落盘：\n  {_REPORT_JSON}\n  {_REPORT_MD}")
