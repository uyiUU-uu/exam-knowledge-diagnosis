"""
题目统计派生层（item_stats）
==============================
诊断模型只输出 per-KP 掌握度，**没有 IRT 的题目难度/区分度参数**
（见 model/diagnosis_model.py：只有 KP 嵌入，无 item parameter）。
因此"难度"在本项目里只能由历史正确率估计 —— 本模块就是那层派生。

两层估计：

(a) 行为派生（数据充分）
    考试集 800 题 / 75,600 条记录 → 每题真实正确率、每 KP 真实正确率。
    这批题**无内容**（无题干），不入推荐池，但它们是唯一的"真实行为锚点"，
    用来给 KP 正确率定标。

(b) 内容题估计（无行为）
    练习库 83 题 + 批改题库 16 题的 99 道内容题没有行为记录，用

        p̂(答对) = clamp( base + Δ(难度), 0.05, 0.97 )
        base     = 0.75 · mastery(学生, KP) + 0.25 · acc(全组, KP)      # 有掌握度
                 = acc(全组, KP) 或 全组均值                            # 冷启动
        Δ(难度)  = 入门 +0.12 / 进阶 0 / 挑战 −0.18                     # 先验，见下

    Δ 的先验口径：以"进阶"为基准（= KP 历史正确率本身），入门略易、挑战略难。
    **注意**：Δ 目前是标定先验，不是拟合结果 —— 因为 800 题无难度标注、
    99 道内容题几乎无行为。practice_behavior_calibration() 会打印现有证据，
    数据上量后可替换为按难度的经验中位数。

**难度适配口径（已实测校准，见下）**

方案原文用的是**绝对**目标区间 60%–75%。实测（83 道内容题 × 75,600 条行为）：
薄弱 (学生, KP) 对的 5,378 个候选中 **0 个**落在该区间内，p̂ 最大仅 0.5679；
全体候选题也只有 22.9% 落带内。原因是本群体偏弱（全局答对率 0.4599）、
KP 级历史正确率全距仅 0.2918~0.6435。

故按确认后的口径改为**学生内相对区间**：

    p_max = 该生在该 KP 上可获得的最易题 p̂ = base + Δ(入门)
    band  = [p_max − REL_BAND_WIDTH, p_max]

薄弱生仍优先该 KP 的最易题（不致挫败），但入门/进阶/挑战能得到区分，
且 fit 不再随 KP 强弱整体漂移（避免与 w₁「薄弱度」共线）。

**残留结构限制（如实记录）**：Δ 是常数先验、且无题目级 IRT 参数，
因此同一 KP 内部 p̂ 的大小顺序对任何学生都一样 —— band 类打分只能表达
「同 KP 内偏易」，无法让高能力学生被推去挑战题。难度**阶梯推进**因此
不放在加权项里，而由重排层用学生的真实作答历史决定起始难度档
（见 recommender.ladder_start_level），这与方案把"难度阶梯"放在重排层一致。

对外接口：
- kp_accuracy()                   {kp_id: {n, correct, acc}}   —— 行为派生
- item_accuracy()                 {examset_id: {n, acc}}       —— 行为派生
- difficulty_delta(difficulty)    Δ 先验
- estimate_p_correct(kp_id, difficulty, mastery=None)
- access_fit(p, p_max)            相对区间可达性（当前生效口径）
- difficulty_fit(p, band)         绝对区间（原口径，保留供回放对比）
- ladder_coverage()               各 KP 的 入门/进阶/挑战 供给覆盖（内容缺口体检）
- practice_behavior_calibration() 内容题现有行为证据（校验 Δ 先验用）
- report()                        汇总

对外接口：
- kp_accuracy()                   {kp_id: {n, correct, acc}}   —— 行为派生
- item_accuracy()                 {examset_id: {n, acc}}       —— 行为派生
- difficulty_delta(difficulty)    Δ 先验
- estimate_p_correct(kp_id, difficulty, mastery=None)
- ladder_coverage()               各 KP 的 入门/进阶/挑战 供给覆盖（内容缺口体检）
- practice_behavior_calibration() 内容题现有行为证据（校验 Δ 先验用）
- report()                        汇总
"""

import csv
import json
import os
import sys
from typing import Dict, List, Optional

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_DATA_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")

# 原始（绝对）目标答对率区间 —— 方案原文口径，实测对薄弱生 0% 可达，
# 保留供离线回放对比用，不参与当前打分。
TARGET_BAND = (0.60, 0.75)

# 当前生效口径：学生内相对区间 [p_max − W, p_max]
REL_BAND_WIDTH = 0.15
REL_BAND_SPAN = 0.20    # 超出带外后线性衰减到 0 的距离

CLAMP_LO, CLAMP_HI = 0.05, 0.97

# 难度相对基准的偏移先验（基准 = 进阶 = KP 历史正确率）
DIFFICULTY_DELTA: Dict[str, float] = {
    "入门": +0.12,
    "进阶": 0.00,
    "挑战": -0.18,
}

DIFFICULTY_ORDER: List[str] = ["入门", "进阶", "挑战"]

_KP_ACC_CACHE: Optional[Dict[int, Dict]] = None
_ITEM_ACC_CACHE: Optional[Dict[str, Dict]] = None
_GLOBAL_ACC_CACHE: Optional[float] = None


def _behavior_rows():
    """逐行产出 (question_id, kp_ids, correct) —— 行为原始数据。"""
    for _sid, qid, kps, correct in _rows_with_sid():
        yield qid, kps, correct


def _pack(correct: int, n: int) -> Dict:
    return {"n": n, "correct": correct, "acc": round(correct / n, 4) if n else None}


def kp_accuracy(force: bool = False) -> Dict[int, Dict]:
    """KP 级历史正确率（考试集行为派生，覆盖全部 65 个知识点）。"""
    global _KP_ACC_CACHE
    if _KP_ACC_CACHE is not None and not force:
        return _KP_ACC_CACHE

    acc: Dict[int, List[int]] = {}
    for _qid, kps, correct in _behavior_rows():
        for kp in kps:
            slot = acc.setdefault(kp, [0, 0])
            slot[0] += correct
            slot[1] += 1
    _KP_ACC_CACHE = {kp: _pack(c, n) for kp, (c, n) in acc.items()}
    return _KP_ACC_CACHE


def item_accuracy(force: bool = False) -> Dict[str, Dict]:
    """题目级历史正确率（考试集 800 题全覆盖，每题的作答人数）。"""
    global _ITEM_ACC_CACHE
    if _ITEM_ACC_CACHE is not None and not force:
        return _ITEM_ACC_CACHE
    acc: Dict[str, List[int]] = {}
    for qid, _kps, correct in _behavior_rows():
        slot = acc.setdefault(qid, [0, 0])
        slot[0] += correct
        slot[1] += 1
    _ITEM_ACC_CACHE = {q: _pack(c, n) for q, (c, n) in acc.items()}
    return _ITEM_ACC_CACHE


def global_accuracy(force: bool = False) -> float:
    """全组总正确率 —— 冷启动兜底。（缓存：初算需扫全表，逐生调用会变成 O(N²)）"""
    global _GLOBAL_ACC_CACHE
    if _GLOBAL_ACC_CACHE is None or force:
        correct = n = 0
        for _qid, _kps, c in _behavior_rows():
            correct += c
            n += 1
        _GLOBAL_ACC_CACHE = round(correct / n, 4) if n else 0.5
    return _GLOBAL_ACC_CACHE


def difficulty_delta(difficulty: Optional[str]) -> float:
    return DIFFICULTY_DELTA.get(str(difficulty), 0.0)


def estimate_p_correct(kp_id: int, difficulty: Optional[str] = None,
                       mastery: Optional[float] = None) -> Dict:
    """估计"该生做对该题"的概率。

    返回 {"p", "base", "delta", "source"}，source 标明 base 的来源，
    便于推荐理由里如实交代"这个分是怎么来的"。
    """
    ka = kp_accuracy().get(int(kp_id))
    kp_acc = ka["acc"] if ka and ka["acc"] is not None else None

    if mastery is not None:
        student_m = min(max(float(mastery), 0.0), 1.0)
        if kp_acc is not None:
            base, source = 0.75 * student_m + 0.25 * kp_acc, "student_mastery+kp_prior"
        else:
            base, source = student_m, "student_mastery_only"
    elif kp_acc is not None:
        base, source = kp_acc, "kp_prior"
    else:
        base, source = global_accuracy(), "global_prior"

    delta = difficulty_delta(difficulty)
    p = min(max(base + delta, CLAMP_LO), CLAMP_HI)
    return {
        "p": round(p, 4),
        "base": round(base, 4),
        "delta": delta,
        "source": source,
        "kp_n": ka["n"] if ka else 0,
    }


def difficulty_fit(p: float, band=None) -> float:
    """【原口径·保留】绝对区间适配度：落进目标区间得满分，越偏离越低。

    实测对薄弱生不可达（0%），仅用于离线回放的对照实验，不参与当前打分。
    """
    lo, hi = band or TARGET_BAND
    return _band_fit(p, lo, hi, 0.35)


def _band_fit(p: float, lo: float, hi: float, span: float) -> float:
    if lo <= p <= hi:
        return 1.0
    dist = (lo - p) if p < lo else (p - hi)
    return round(max(0.0, 1.0 - dist / span), 4)


def achievable_p_max(kp_id: int, mastery: Optional[float] = None) -> float:
    """该生在该 KP 上**可达到的最高答对概率**（取最易难度档）。"""
    base = estimate_p_correct(kp_id, "进阶", mastery)["base"]
    return min(max(base + max(DIFFICULTY_DELTA.values()), CLAMP_LO), CLAMP_HI)


def relative_band(kp_id: int, mastery: Optional[float] = None,
                  width: float = REL_BAND_WIDTH) -> tuple:
    """学生内相对目标带 [p_max − width, p_max]。"""
    p_max = achievable_p_max(kp_id, mastery)
    return (round(max(p_max - width, 0.0), 4), round(p_max, 4))


def access_fit(p: float, kp_id: int, mastery: Optional[float] = None,
               width: float = REL_BAND_WIDTH) -> float:
    """【当前口径】难度可达性：离该生该 KP 的可达上限越近越好，越难越罚。

    作用是把「太难 → 挫败」这一护栏量化；虽然不能随能力翻转难度偏好，
    但能有效拦住"给 14% 答对率的薄弱生推挑战题"。
    """
    _lo, hi = relative_band(kp_id, mastery, width)
    return _band_fit(p, hi - width, hi, REL_BAND_SPAN)


def ladder_coverage() -> Dict:
    """难度阶梯供给覆盖：每个 KP 有几道 入门/进阶/挑战 内容题。

    这是"难度阶梯重排"的原料体检 —— 方案指定内容供给为最高 ROI 缺口。
    """
    from utils.question_bank import QUESTIONS

    per_kp: Dict[int, Dict[str, int]] = {}
    for q in QUESTIONS:
        slot = per_kp.setdefault(int(q["kp_id"]),
                                 {d: 0 for d in DIFFICULTY_ORDER})
        d = q.get("difficulty")
        if d in slot:
            slot[d] += 1

    full, partial, empty = [], [], []
    for kp in sorted(per_kp):
        slot = per_kp[kp]
        have = sum(1 for d in DIFFICULTY_ORDER if slot[d] > 0)
        (full if have == 3 else partial if have > 0 else empty).append(kp)

    return {
        "per_kp": per_kp,
        "kp_total": len(per_kp),
        "kp_with_full_ladder": len(full),
        "kp_with_partial_ladder": len(partial),
        "ladder_fill_rate": round(
            sum(1 for kp in per_kp for d in DIFFICULTY_ORDER if per_kp[kp][d] > 0)
            / (len(per_kp) * 3), 4) if per_kp else 0.0,
        "missing_challenge": sorted(
            kp for kp in per_kp if per_kp[kp]["挑战"] == 0),
    }


def practice_behavior_calibration() -> Dict:
    """用内容题现有的（稀少）真实作答，检验 Δ 先验是否站得住。

    样本量通常很小，结论只能当参考 —— 如实打印，不夸大。
    """
    from utils.question_bank import get_question_by_id

    by_diff: Dict[str, List[int]] = {d: [] for d in DIFFICULTY_ORDER}
    path = os.path.join(_DATA_DIR, "progress_data.json")
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            for r in data.get("records", []):
                q = get_question_by_id(str(r.get("question_id")))
                if q is None or q.get("difficulty") not in by_diff:
                    continue
                by_diff[q["difficulty"]].append(1 if r.get("correct") else 0)
        except (json.JSONDecodeError, OSError):
            pass

    out = {}
    for d, vals in by_diff.items():
        n = len(vals)
        out[d] = {
            "n": n,
            "acc": round(sum(vals) / n, 4) if n else None,
            "delta_prior": DIFFICULTY_DELTA[d],
        }
    total = sum(v["n"] for v in out.values())
    return {
        "by_difficulty": out,
        "total_samples": total,
        "verdict": ("样本不足，Δ 先验保持不变"
                    if total < 30 else "样本可用，建议以经验中位数替换 Δ 先验"),
    }


# ==================== 不依赖 torch 的掌握度代理 ====================
# 离线回放评估与模块自检需要在没有诊断模型（不装 torch）的环境下也能跑，
# 这里用与模型同源的答题记录算一个平滑代理：
#     mastery ≈ (该生该 KP 答对数 + 先验强度 × KP 整体正确率) / (作答数 + 先验强度)
# 它是**代理**，不是模型输出；线上链路仍以 CognitiveDiagnosisModel 为准。

_PRIOR_STRENGTH = 4.0


def student_mastery_proxy(student_id) -> Dict[int, float]:
    """按答题记录估计某生 65 个 KP 的掌握度代理。无记录用 KP 先验兜底。"""
    stats: Dict[int, List[int]] = {}
    for sid, _qid, kps, correct in _rows_with_sid():
        if sid != str(student_id):
            continue
        for kp in kps:
            slot = stats.setdefault(kp, [0, 0])
            slot[0] += correct
            slot[1] += 1

    prior = kp_accuracy()
    out: Dict[int, float] = {}
    for kp in range(1, 66):
        kp_acc = (prior.get(kp) or {}).get("acc")
        base = kp_acc if kp_acc is not None else global_accuracy()
        c, n = stats.get(kp, [0, 0])
        out[kp] = round((c + _PRIOR_STRENGTH * base) / (n + _PRIOR_STRENGTH), 4)
    return out


def _rows_with_sid():
    """行为原始行：(student_id, question_id, kp_ids, correct)。"""
    path = os.path.join(_DATA_DIR, "c_exam_data.csv")
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            sid = str(row.get("student_id", "")).strip()
            qid = str(row.get("question_id", "")).strip()
            if not sid or not qid:
                continue
            try:
                kps = [int(k) for k in json.loads(row.get("kp_ids") or "[]")]
            except (json.JSONDecodeError, TypeError):
                kps = []
            try:
                correct = 1 if int(row.get("correct") or 0) == 1 else 0
            except (TypeError, ValueError):
                correct = 0
            yield sid, qid, kps, correct


def band_reachability() -> Dict:
    """可达性体检：原（绝对）口径 vs 现（相对）口径，在不同掌握度水平上的效果。

    这是上面那条"60–75% 对薄弱生不可达"结论的可复现证据来源。
    """
    from utils.question_bank import QUESTIONS

    out = []
    for mastery in (None, 0.20, 0.30, 0.40, 0.55, 0.70):
        abs_hits = rel_hits = 0
        n = 0
        for q in QUESTIONS:
            kp = int(q["kp_id"])
            p = estimate_p_correct(kp, q["difficulty"], mastery)["p"]
            n += 1
            if TARGET_BAND[0] <= p <= TARGET_BAND[1]:
                abs_hits += 1
            lo, hi = relative_band(kp, mastery)
            if lo <= p <= hi:
                rel_hits += 1
        out.append({
            "mastery": mastery,
            "abs_band_hit": round(abs_hits / n, 4) if n else 0.0,
            "rel_band_hit": round(rel_hits / n, 4) if n else 0.0,
        })
    return {
        "absolute_band": list(TARGET_BAND),
        "relative_width": REL_BAND_WIDTH,
        "by_mastery": out,
    }


def report() -> Dict:
    ka = kp_accuracy()
    ia = item_accuracy()
    ladder = ladder_coverage()
    accs = [v["acc"] for v in ka.values() if v["acc"] is not None]
    return {
        "behavior": {
            "kp_covered": len(ka),
            "items_covered": len(ia),
            "rows": sum(v["n"] for v in ia.values()),
            "global_accuracy": global_accuracy(),
            "kp_acc_min": min(accs) if accs else None,
            "kp_acc_max": max(accs) if accs else None,
            "kp_acc_spread": round(max(accs) - min(accs), 4) if accs else None,
        },
        "absolute_band": list(TARGET_BAND),
        "relative_band_width": REL_BAND_WIDTH,
        "difficulty_delta": DIFFICULTY_DELTA,
        "ladder": {
            "kp_total": ladder["kp_total"],
            "ladder_fill_rate": ladder["ladder_fill_rate"],
            "kp_missing_challenge": len(ladder["missing_challenge"]),
        },
        "calibration": practice_behavior_calibration(),
    }


if __name__ == "__main__":
    r = report()
    print("[自检] 行为派生层")
    for k, v in r["behavior"].items():
        print(f"  - {k}: {v}")
    print(f"[自检] 原（绝对）区间 {r['absolute_band']} -> 现（相对）区间 "
          f"[p_max−{r['relative_band_width']}, p_max]")
    print(f"[自检] Δ先验: {r['difficulty_delta']}")
    print(f"[自检] 难度阶梯: KP {r['ladder']['kp_total']} 个，"
          f"填充率 {r['ladder']['ladder_fill_rate']:.1%}，"
          f"缺挑战题 KP {r['ladder']['kp_missing_challenge']} 个")
    print(f"[自检] Δ先验校验: {r['calibration']['verdict']} "
          f"(样本 {r['calibration']['total_samples']})")

    print("\n[自检] 可达性对比（落带比例）")
    for row in band_reachability()["by_mastery"]:
        m = "KP先验" if row["mastery"] is None else f"{row['mastery']:.2f}"
        print(f"  掌握度 {m:>6s} | 原绝对区间 {row['abs_band_hit']:6.1%} "
              f"| 现相对区间 {row['rel_band_hit']:6.1%}")

    print("\n[自检] 估计示例（kp=45, mastery=0.31）")
    for diff in DIFFICULTY_ORDER:
        e = estimate_p_correct(45, diff, mastery=0.31)
        print(f"  {diff}: p̂={e['p']:<7} access_fit={access_fit(e['p'], 45, 0.31):<6} "
              f"(原绝对口径 {difficulty_fit(e['p'])})")
    print(f"  可达上限 p_max={achievable_p_max(45, 0.31)} "
          f"相对带={relative_band(45, 0.31)}")
