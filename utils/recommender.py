"""
单层可解释加权排序器（recommender）
======================================
方案明确"放弃 DeepFM，改单层可解释加权排序"。理由是可实测的：可推物料池
只有 224 道内容题（208 练习 + 16 批改题库），一次处方展示约 10 道，
漏斗收缩比仅 ~22:1，中间层几乎空转；且无曝光日志 → 无负样本 → 严重选择偏差。
硬上深度模型等于在没标签、没原料的情况下建流水线。

打分公式（权重可配、可解释、无训练）：

    score = w₁·薄弱度 + w₂·难度可达性 + w₃·前置就绪度 + w₄·错题重练 + w₅·新颖性

    ｜项｜定义｜作用｜
    ｜w₁ 薄弱度      ｜1 − mastery(KP)                        ｜"哪里不会补哪里"
    ｜w₂ 难度可达性  ｜相对目标带的可达性（见 item_stats）        ｜护栏：太难 → 挫败
    ｜w₃ 前置就绪度  ｜该 KP 直接前置的平均掌握度                ｜护栏：别在没打地基时盖楼
    ｜w₄ 错题重练    ｜该题是否在错题本里                       ｜对标讯飞的"错题定期重练"
    ｜w₅ 新颖性      ｜是否既未作答也未曝光过                   ｜探索，避免反复推同几道

**关于 w₂ 的口径**：方案原文写的是绝对目标区间 60%–75%，实测对薄弱生
0% 可达（见 item_stats 模块文档），经确认改为**学生内相对区间**
[p_max − 0.15, p_max]。残留结构限制：Δ 是常数先验且无题目级 IRT，
band 类打分只能表达"同 KP 内偏易"，无法让高能力学生被推去挑战题。
因此**难度阶梯推进不放在加权项**，而由重排层用学生的真实作答历史决定
起始难度档（ladder_start_level）—— 这与方案把"难度阶梯"归在重排层一致。

重排层（硬约束 + 配额）：
1. 前置先修必须排在后继之前（拓扑序，破坏它等于破坏"根因溯源→学习路径"叙事）
2. 同一 KP 不相邻超过 2 题
3. 同一 KP 内按该生的起始难度档起排（难度阶梯）
4. 尽量覆盖 ≥3 个不同薄弱 KP（多样性）

召回：薄弱 KP + 其薄弱前置（图谱召回）—— 这是纯协同过滤做不到的
"教学合理性"通道，也是本项目区别于通用推荐方案的一张牌。

对外接口：
- recommend(student_id, mastery_map, kg, limit, ...) -> dict
- resolve_policy(student_id) / set_active_policy(...) / policy_config()
- DEFAULT_WEIGHTS
"""

import json
import os
import sys
from datetime import datetime
from typing import Dict, List, Optional, Tuple

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils import item_stats                                  # noqa: E402
from utils.item_master import make_key, split_key              # noqa: E402
from utils.question_bank import QUESTIONS                      # noqa: E402

_DATA_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
_POLICY_PATH = os.path.join(_DATA_DIR, "policy_config.json")

WEAK_THRESHOLD = 0.40        # KP 薄弱阈值（与诊断/处方口径一致）
PREREQ_THRESHOLD = 0.55      # 前置被认为"还没打好地基"的阈值
MIN_DISTINCT_KP = 3          # 单次处方最少覆盖的薄弱 KP 数
MAX_SAME_KP_RUN = 2          # 同一 KP 允许连续出现的最大题数

DEFAULT_WEIGHTS: Dict[str, float] = {
    "weak": 0.30,
    "access": 0.25,
    "ready": 0.20,
    "retry": 0.15,
    "novel": 0.10,
}

_WEIGHT_KEYS = tuple(DEFAULT_WEIGHTS.keys())

_DEFAULT_POLICIES = {
    "rule_baseline": {
        "label": "规则基线：纯薄弱度排序（只用 w₁）",
        "weights": {"weak": 1.0, "access": 0.0, "ready": 0.0, "retry": 0.0, "novel": 0.0},
    },
    "weighted_v1": {
        "label": "单层可解释加权 v1",
        "weights": dict(DEFAULT_WEIGHTS),
    },
}


# ==================== 策略配置与灰度 ====================

def _default_policy_config() -> Dict:
    return {
        "version": 1,
        "active": "weighted_v1",
        "policies": _DEFAULT_POLICIES,
        "buckets": {"default": "weighted_v1", "by_student_prefix": {}},
        "rollouts": [],
    }


def policy_config() -> Dict:
    if os.path.exists(_POLICY_PATH):
        try:
            with open(_POLICY_PATH, encoding="utf-8") as f:
                cfg = json.load(f)
            if cfg.get("policies"):
                return cfg
        except (json.JSONDecodeError, OSError):
            pass
    cfg = _default_policy_config()
    save_policy_config(cfg)
    return cfg


def save_policy_config(cfg: Dict) -> str:
    os.makedirs(_DATA_DIR, exist_ok=True)
    tmp = _POLICY_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=1)
    os.replace(tmp, _POLICY_PATH)
    return _POLICY_PATH


def resolve_policy(student_id=None) -> str:
    """决定该生走哪个策略版本 —— 支持按学号前缀做分桶灰度。

    说明：本项目数据无"班级"字段（单群体 252 人），因此方案里的"班级灰度"
    实际以 **学号前缀分桶 + 单群体前后对照** 落地；多班部署后把班级映射成
    前缀即可复用同一机制。
    """
    cfg = policy_config()
    buckets = cfg.get("buckets") or {}
    sid = str(student_id) if student_id is not None else None
    if sid is not None:
        for prefix, variant in (buckets.get("by_student_prefix") or {}).items():
            if sid.startswith(str(prefix)) and variant in cfg["policies"]:
                return variant
    variant = buckets.get("default") or cfg.get("active") or "weighted_v1"
    return variant if variant in cfg["policies"] else "weighted_v1"


def weights_for(policy_name: str) -> Dict[str, float]:
    cfg = policy_config()
    pol = cfg["policies"].get(policy_name) or _DEFAULT_POLICIES["weighted_v1"]
    w = dict(DEFAULT_WEIGHTS)
    w.update({k: float(v) for k, v in (pol.get("weights") or {}).items() if k in w})
    return w


def set_active_policy(policy_name: str, note: str = "") -> Dict:
    """切换生效策略，并登记一条灰度记录（供"前后对照"用）。"""
    cfg = policy_config()
    if policy_name not in cfg["policies"]:
        raise ValueError(f"未知策略 {policy_name!r}；可选 "
                         f"{', '.join(cfg['policies'])}")
    prev = cfg.get("active")
    cfg["active"] = policy_name
    cfg.setdefault("rollouts", []).append({
        "at": datetime.now().isoformat(timespec="seconds"),
        "from": prev,
        "to": policy_name,
        "note": note,
    })
    save_policy_config(cfg)
    return {"previous": prev, "active": policy_name, "note": note}


# ==================== 学生侧特征 ====================

def _practice_records(student_id) -> List[Dict]:
    path = os.path.join(_DATA_DIR, "progress_data.json")
    if not os.path.exists(path):
        return []
    try:
        with open(path, encoding="utf-8") as f:
            recs = json.load(f).get("records", [])
    except (json.JSONDecodeError, OSError):
        return []
    from api.security import same_student_id
    out = [r for r in recs if same_student_id(r.get("student_id"), student_id)]
    out.sort(key=lambda r: str(r.get("timestamp", "")))
    return out


def student_profile(student_id, records=None, exposed_keys=None) -> Dict:
    """学生侧特征；可注入当前存储的历史/曝光快照，未传时读取本地记录。"""
    from utils.question_bank import get_question_by_id
    from api.security import same_student_id
    from utils.item_master import ItemMasterError

    per_item: Dict[str, Dict] = {}
    history = _practice_records(student_id) if records is None else sorted(
        (r for r in records if same_student_id(r.get("student_id"), student_id)),
        key=lambda r: str(r.get("timestamp", "")))
    for r in history:
        qid = str(r.get("question_id", "")).strip()
        if ":" in qid:
            try:
                source, qid = split_key(qid)
            except ItemMasterError:
                continue
            if source != "practice":
                continue
        q = get_question_by_id(qid)
        if q is None:
            continue
        slot = per_item.setdefault(make_key("practice", qid), {
            "n": 0, "correct": 0, "last_correct": None,
            "kp_id": int(q["kp_id"]), "difficulty": q.get("difficulty"),
            "last_at": None,
        })
        slot["n"] += 1
        slot["correct"] += 1 if r.get("correct") else 0
        slot["last_correct"] = bool(r.get("correct"))
        slot["last_at"] = r.get("timestamp")

    # 逐 KP 的难度进度：哪些难度档已经做对过
    kp_progress: Dict[int, Dict] = {}
    for key, s in per_item.items():
        kp = s["kp_id"]
        p = kp_progress.setdefault(kp, {
            "correct_levels": set(), "attempted_levels": set(),
            "wrong_keys": set(), "seen_keys": set(),
        })
        p["seen_keys"].add(key)
        p["attempted_levels"].add(s["difficulty"])
        if s["correct"] > 0:
            p["correct_levels"].add(s["difficulty"])
        if s["last_correct"] is False:
            p["wrong_keys"].add(key)
        elif s["last_correct"] is True:
            p["wrong_keys"].discard(key)

    # 曝光（含非作答曝光）
    if exposed_keys is not None:
        exposed = set(exposed_keys)
    else:
        try:
            from utils.exposure_log import exposure_counts
            exposed = set(exposure_counts(student_id))
        except Exception:                       # noqa: BLE001  日志不可用时降级
            exposed = set()

    return {
        "per_item": per_item,
        "kp_progress": kp_progress,
        "wrong_keys": {k for k, s in per_item.items() if s["last_correct"] is False},
        "answered_keys": set(per_item.keys()),
        "exposed_keys": exposed,
    }


def ladder_start_level(kp_id: int, profile: Dict) -> Dict:
    """该生在该 KP 上应从哪一档难度起步（用**真实作答历史**决定，非假设）。

    已在本 KP 做对过 入门 → 起步进阶；做对过 进阶 → 起步挑战；无历史 → 从入门起。
    """
    ladder = ["入门", "进阶", "挑战"]
    p = (profile.get("kp_progress") or {}).get(int(kp_id))
    if not p or not p.get("correct_levels"):
        return {"start": "入门", "basis": "no_history",
                "note": "该知识点尚无作答记录，从入门档起步"}
    reached = [d for d in ladder if d in p["correct_levels"]]
    if not reached:
        return {"start": "入门", "basis": "no_history",
                "note": "该知识点尚无有效难度档的作答记录，从入门档起步"}
    idx = min(max(ladder.index(d) for d in reached) + 1, len(ladder) - 1)
    return {
        "start": ladder[idx],
        "basis": "answered_correctly",
        "note": f"已在 {'、'.join(reached)} 档做对过，从 {ladder[idx]} 档起步",
    }


# ==================== 候选集（图谱召回） ====================

def candidate_kps(kg, mastery_map: Dict[int, float]) -> Tuple[List[int], Dict[int, str]]:
    """图谱召回：薄弱 KP + 其"还没打好地基"的薄弱前置。

    返回 (KP 列表, {kp_id: 召回原因})。
    """
    reason: Dict[int, str] = {}
    weak = [kp for kp, m in mastery_map.items()
            if kp in kg.nodes and m < WEAK_THRESHOLD]
    pool = set(weak)
    for kp in weak:
        reason[kp] = "weak"
    for kp in weak:
        for pre in kg.nodes[kp].prerequisites:
            if pre in kg.nodes and mastery_map.get(pre) is not None and mastery_map[pre] < PREREQ_THRESHOLD:
                pool.add(pre)
                reason.setdefault(pre, f"prereq_of_{kp}")
    if not pool:        # 无薄弱点：退化为掌握度最低的若干 KP
        for kp in sorted(mastery_map, key=lambda k: mastery_map[k])[:5]:
            if kp in kg.nodes:
                pool.add(kp)
                reason[kp] = "lowest_mastery"
    return sorted(pool), reason


# ==================== 打分 ====================

def _score_item(q: Dict, kp_id: int, mastery: Optional[float],
                readiness: float, profile: Dict, w: Dict) -> Dict:
    p_info = item_stats.estimate_p_correct(kp_id, q.get("difficulty"), mastery)
    p_hat = p_info["p"]
    fit = item_stats.access_fit(p_hat, kp_id, mastery)

    key = make_key("practice", q["id"])
    is_retry = key in profile["wrong_keys"]
    seen = key in profile["answered_keys"] or key in profile["exposed_keys"]
    novel = 0.0 if seen else 1.0

    weak = 1.0 - (mastery if mastery is not None else 0.5)
    detail = {
        "weak": round(weak, 4),
        "access": round(fit, 4),
        "ready": round(readiness, 4),
        "retry": 1.0 if is_retry else 0.0,
        "novel": novel,
    }
    score = sum(w.get(k, 0.0) * detail[k] for k in _WEIGHT_KEYS)
    return {
        "item_key": key,
        "p_hat": p_hat,
        "p_source": p_info["source"],
        "score": round(score, 4),
        "score_detail": detail,
        "is_retry": is_retry,
        "is_novel": bool(novel),
        "seen_before": seen,
    }


def _build_reason(kg, kp_id: int, mastery: Optional[float], q: Dict,
                  readiness: float, unready: List[int], start_info: Dict,
                  scored: Dict, mastery_map: Dict[int, float]) -> List[str]:
    """生成可读推荐理由 —— 方案要求"推荐理由必带"，成本极低、信任收益极高。"""
    kp_name = kg.get_kp_name(kp_id)
    out = []
    if mastery is not None:
        out.append(f"{kp_name}（KP{kp_id}）掌握度 {mastery:.2f}，是当前薄弱环节")
    else:
        out.append(f"{kp_name}（KP{kp_id}）：该生暂无诊断数据，按全组共性薄弱推荐")

    pre = kg.nodes[kp_id].prerequisites if kp_id in kg.nodes else []
    if pre:
        parts = []
        for p in pre:
            pm = mastery_map.get(p)
            parts.append(f"{kg.get_kp_name(p)}({pm:.2f})" if pm is not None
                         else kg.get_kp_name(p))
        pre_txt = "、".join(parts)
        if unready:
            weak_txt = "、".join(f"{kg.get_kp_name(p)}({mastery_map[p]:.2f})" for p in unready)
            out.append(f"其前置 {weak_txt} 尚未达标，建议与前置一并复习")
        missing = [p for p in pre if mastery_map.get(p) is None]
        if missing:
            missing_txt = "、".join(kg.get_kp_name(p) for p in missing)
            out.append(f"前置（{missing_txt}）暂无本次考试或个体诊断证据，尚不能确认是否就绪")
        elif not unready:
            out.append(f"前置（{pre_txt}）已就绪，可以攻这一环")

    out.append(f"难度 {q.get('difficulty')}，预估答对率 {scored['p_hat']:.0%}"
               f"，{start_info['note']}")
    if scored["is_retry"]:
        out.append("该题此前答错过，属于错题重练")
    elif scored["is_novel"]:
        out.append("该题尚未练过（新颖性加分）")
    return out


# ==================== 重排 ====================

def _kp_order(kg, kp_ids: List[int], kp_priority: Dict[int, float]) -> List[int]:
    """KP 组排序：**前置约束优先 + 分数优先**的拓扑排序。

    只对真正存在前置关系的 KP 对强制先后；无关系的 KP 之间按该组的最高分排序。
    直接用全局拓扑序会把无关的低分 KP 挤到高分 KP 前面，那样推荐首位就废了。
    """
    import heapq

    s = set(kp_ids)
    deps = {}
    for b in s:
        try:
            anc = set(kg.get_prerequisites_closure(b))
        except Exception:                       # noqa: BLE001
            anc = set()
        deps[b] = {a for a in anc if a in s and a != b}

    indep = {b: len(v) for b, v in deps.items()}
    children: Dict[int, set] = {}
    for b, ds in deps.items():
        for a in ds:
            children.setdefault(a, set()).add(b)

    heap = [(-kp_priority.get(k, 0.0), k) for k in s if indep[k] == 0]
    heapq.heapify(heap)
    out: List[int] = []
    while heap:
        _, k = heapq.heappop(heap)
        out.append(k)
        for c in sorted(children.get(k, ())):
            indep[c] -= 1
            if indep[c] == 0:
                heapq.heappush(heap, (-kp_priority.get(c, 0.0), c))

    for k in sorted(s - set(out), key=lambda x: -kp_priority.get(x, 0.0)):
        out.append(k)       # 环或异常兜底：不阻断推荐
    return out


def _rerank(items: List[Dict], kg, start_levels: Dict[int, str]) -> List[Dict]:
    """重排：①前置在前 ②同 KP 限流 ③同 KP 内难度阶梯 ④KP 多样性。

    做法是**带约束的交错合并**，而不是"先按 KP 分块拼接、再截断前 N 题"。

    为什么必须交错：约束语义是「任意一道先修题都必须排在后继题之前」
    （见 check_constraints ①），也就是某 KP 的全部题都要排在其全部后继之前。
    因此"事后把某 KP 的题换到别的块去"这类修补，交换区间必然跨越该 KP 的
    后继块，交换后立刻违反先修序，紧接着的先修修复又把它推回原位 —— 连排
    上限就被这样悄悄破坏（实测复现：KP15/KP64，15 是 64 的先修）。
    补题之后每个 KP 有 3~5 道题，这种"块内连排"从个别学生扩散到多数学生。

    交错合并规则：
    - 只有「全部祖先都已排空」的 KP 才可取题 —— 天然满足先修约束；
    - 每次取当前可选题中分数最高的一道；
    - 同一 KP 连续取题不超过 MAX_SAME_KP_RUN，除非没有别的可选项
      （此时保留连排：前置约束优先于多样性，与方案一致）；
    - 组内顺序仍为：起始难度档优先 → 档内难度阶梯升序 → 同档分数降序。
    """
    ladder_rank = {"入门": 0, "进阶": 1, "挑战": 2}

    def level_key(kp_id: int, difficulty: str) -> Tuple[int, int]:
        """起始档及之上的先排，低于起始档的后排（起始档前是复习，档后是攻坚）。"""
        start = start_levels.get(kp_id, "入门")
        return (0 if ladder_rank.get(difficulty, 9) >= ladder_rank.get(start, 0)
                else 1, ladder_rank.get(difficulty, 9))

    # ① 分组：组内顺序 = 起始档优先 → 难度阶梯升序 → 同档分数降序
    buckets: Dict[int, List[Dict]] = {}
    for it in items:
        buckets.setdefault(it["kp_id"], []).append(it)
    for kp, group in buckets.items():
        group.sort(key=lambda x: (*level_key(kp, x["difficulty"]), -x["score"]))

    # ② KP 拓扑序（前置在前 + 分数优先）—— 并列时决定取题优先级
    kp_priority: Dict[int, float] = {kp: max(x["score"] for x in g)
                                     for kp, g in buckets.items()}
    kp_order = _kp_order(kg, sorted(kp_priority), kp_priority)
    rank = {kp: i for i, kp in enumerate(kp_order)}

    closure: Dict[int, set] = {}

    def _closure(kp: int) -> set:
        if kp not in closure:
            try:
                closure[kp] = set(kg.get_prerequisites_closure(kp))
            except Exception:                   # noqa: BLE001
                closure[kp] = set()
        return closure[kp]

    # ③ 交错合并
    pos: Dict[int, int] = {kp: 0 for kp in buckets}
    total = sum(len(g) for g in buckets.values())
    ordered: List[Dict] = []
    last_kp: Optional[int] = None
    run = 0

    while len(ordered) < total:
        ready = [kp for kp, group in buckets.items()
                 if pos[kp] < len(group)
                 and all(pos.get(anc, 0) >= len(buckets.get(anc, ()))
                         for anc in _closure(kp))]
        if not ready:                     # KP 图是 DAG，理论上不可达；兜底不中断
            ready = [kp for kp, g in buckets.items() if pos[kp] < len(g)]

        # 同 KP 限流：先排除已达连排上限的 KP，除非它是唯一可选项
        pool = [kp for kp in ready
                if not (kp == last_kp and run >= MAX_SAME_KP_RUN)] or ready

        best = min(pool, key=lambda kp: (-buckets[kp][pos[kp]]["score"],
                                         rank.get(kp, 0)))
        ordered.append(buckets[best][pos[best]])
        pos[best] += 1
        run = run + 1 if best == last_kp else 1
        last_kp = best

    return ordered


# ==================== 主入口 ====================

def score_pair(kp_id: int, difficulty: Optional[str], mastery: Optional[float],
               readiness: float, w: Dict[str, float],
               is_retry: bool = False, is_novel: bool = True) -> Dict:
    """对任意 (知识点, 难度) 候选打分 —— 供离线回放复用同一套公式。

    与线上 `recommend` 用的是同一份权重与同一个相对区间口径，
    保证"离线评估的策略"和"线上生效的策略"是同一个东西（避免训练-服务偏移）。
    """
    p_info = item_stats.estimate_p_correct(kp_id, difficulty, mastery)
    p_hat = p_info["p"]
    fit = item_stats.access_fit(p_hat, kp_id, mastery)
    weak = 1.0 - (mastery if mastery is not None else 0.5)
    detail = {
        "weak": round(weak, 4),
        "access": round(fit, 4),
        "ready": round(readiness, 4),
        "retry": 1.0 if is_retry else 0.0,
        "novel": 1.0 if is_novel else 0.0,
    }
    return {
        "score": round(sum(w.get(k, 0.0) * detail[k] for k in _WEIGHT_KEYS), 4),
        "score_detail": detail,
        "p_hat": p_hat,
        "p_source": p_info["source"],
    }


def readiness_of(kg, kp_id: int, mastery_map: Dict[int, float]) -> float:
    prereqs = kg.nodes[kp_id].prerequisites if kp_id in kg.nodes else []
    md = [mastery_map[p] if mastery_map.get(p) is not None else 0.5 for p in prereqs]
    return round(sum(md) / len(md), 4) if md else 1.0


def recommend(student_id, mastery_map: Optional[Dict[int, float]], kg,
              limit: int = 10, policy: Optional[str] = None,
              profile: Optional[Dict] = None,
              class_mastery: Optional[Dict[int, List[float]]] = None) -> Dict:
    """生成个性化练习推荐（单层可解释加权排序 + 重排约束）。

    mastery_map 为 None 时（新学生冷启动）用 class_mastery 的均值兜底，
    与方案「无探测则用班级共性画像兜底」一致。
    """
    policy_name = policy or resolve_policy(student_id)
    w = weights_for(policy_name)
    profile = profile if profile is not None else student_profile(student_id)

    # 冷启动：无个体画像 → 用班级共性画像
    cold_start = False
    if not mastery_map:
        cold_start = True
        if class_mastery:
            mastery_map = {kp: float(sum(v) / len(v)) for kp, v in class_mastery.items()
                           if v}
        else:
            mastery_map = {int(q["kp_id"]): item_stats.global_accuracy()
                           for q in QUESTIONS}
    mastery_map = {int(k): float(v) for k, v in mastery_map.items()}

    pool_kps, recall_reason = candidate_kps(kg, mastery_map)
    pool_set = set(pool_kps)

    candidates = [q for q in QUESTIONS if int(q["kp_id"]) in pool_set]

    # 前置就绪度
    readiness: Dict[int, float] = {}
    unready: Dict[int, List[int]] = {}
    for kp in pool_kps:
        prereqs = kg.nodes[kp].prerequisites if kp in kg.nodes else []
        readiness[kp] = readiness_of(kg, kp, mastery_map)
        unready[kp] = [p for p in prereqs
                       if mastery_map.get(p) is not None and mastery_map[p] < PREREQ_THRESHOLD]

    start_levels = {kp: ladder_start_level(kp, profile)["start"] for kp in pool_kps}

    scored: List[Dict] = []
    for q in candidates:
        kp = int(q["kp_id"])
        m = mastery_map.get(kp)
        s = _score_item(q, kp, m, readiness[kp], profile, w)
        s.update({
            "kp_id": kp,
            "kp_name": kg.get_kp_name(kp),
            "chapter": kg.nodes[kp].chapter if kp in kg.nodes else "",
            "difficulty": q.get("difficulty"),
            "stem": q["stem"],
            "options": q.get("options"),
            "error_pattern": q.get("error_pattern"),
            "analysis": q.get("analysis"),
            "mastery": round(m, 4) if m is not None else None,
            "recall_reason": recall_reason.get(kp, "weak"),
        })
        s["reasons"] = _build_reason(kg, kp, m, q, readiness[kp], unready[kp],
                                     {"note": ladder_start_level(kp, profile)["note"]},
                                     s, mastery_map)
        s["reason"] = s["reasons"][0]
        scored.append(s)

    scored.sort(key=lambda x: -x["score"])
    ordered = _rerank(scored, kg, start_levels)
    picked = ordered[:limit]

    distinct_kp = len({it["kp_id"] for it in picked})
    return {
        "student_id": str(student_id),
        "policy": policy_name,
        "policy_label": (policy_config()["policies"].get(policy_name) or {}).get("label", ""),
        "weights": w,
        "cold_start": cold_start,
        "candidate_kp_count": len(pool_kps),
        "candidate_item_count": len(candidates),
        "distinct_kp": distinct_kp,
        "diversity_ok": distinct_kp >= min(MIN_DISTINCT_KP, len(pool_kps)),
        "ladder_start": {str(k): v for k, v in start_levels.items()},
        "items": picked,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def check_constraints(rec: Dict, kg) -> Dict:
    """校验重排硬约束是否真的成立（自检与离线回放共用）。"""
    items = rec["items"]
    kps = [it["kp_id"] for it in items]

    # ① 前置先修必须排在后继之前。
    #    遍历所有 i<j 对：若位置更靠后的 b 是位置更靠前的 a 的前置，即为违规。
    violations = []
    for i, a in enumerate(kps):
        if a not in kg.nodes:
            continue
        for j in range(i + 1, len(kps)):
            b = kps[j]
            if b in kg.nodes[a].prerequisites:
                violations.append({"pre": b, "post": a,
                                   "pre_pos": j, "post_pos": i})

    # ② 同一 KP 连续出现不超过 MAX_SAME_KP_RUN
    run_max = run = 1
    for i in range(1, len(kps)):
        run = run + 1 if kps[i] == kps[i - 1] else 1
        run_max = max(run_max, run)

    # ③ KP 多样性
    distinct = len(set(kps))

    return {
        "prereq_violations": violations,
        "prereq_ok": not violations,
        "max_same_kp_run": run_max,
        "same_kp_run_ok": run_max <= MAX_SAME_KP_RUN,
        "distinct_kp": distinct,
        "diversity_ok": rec.get("diversity_ok", False),
    }


if __name__ == "__main__":
    from knowledge_graph.kg_builder import KnowledgeGraph

    kg = KnowledgeGraph()
    kg.build_graph()

    SID = "1"
    mastery = item_stats.student_mastery_proxy(SID)      # 不依赖 torch 的代理
    weak = sorted((k for k, v in mastery.items() if v < WEAK_THRESHOLD),
                  key=lambda k: mastery[k])
    print(f"[自检] 学生 {SID} 掌握度代理已算；薄弱 KP {len(weak)} 个，"
          f"最弱 5 个：{[(k, mastery[k]) for k in weak[:5]]}")
    print(f"[自检] 训练/曝光历史：已作答 "
          f"{len(student_profile(SID)['answered_keys'])} 题，"
          f"待重练 {len(student_profile(SID)['wrong_keys'])} 题")

    for pol in ("rule_baseline", "weighted_v1"):
        rec = recommend(SID, mastery, kg, limit=10, policy=pol)
        chk = check_constraints(rec, kg)
        print(f"\n[自检] 策略 {pol} <- {rec['policy_label']}")
        print(f"  候选 KP {rec['candidate_kp_count']} 个 / 候选题 "
              f"{rec['candidate_item_count']} 道 -> 取 {len(rec['items'])} 道")
        print(f"  约束：前置顺序 {'OK' if chk['prereq_ok'] else '违反 ' + str(chk['prereq_violations'])}"
              f" | 同KP最长连排 {chk['max_same_kp_run']}"
              f" | 覆盖 KP {chk['distinct_kp']}")
        for it in rec["items"][:5]:
            print(f"    {it['item_key']:<15} [{it['difficulty']}] "
                  f"score={it['score']:.4f} p̂={it['p_hat']:.2f} "
                  f"KP{it['kp_id']} {it['kp_name']}")
            print(f"       理由：{it['reason']}")
