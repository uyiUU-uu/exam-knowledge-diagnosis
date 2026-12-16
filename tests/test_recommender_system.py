"""推荐系统落地模块的回归测试（P0–P2）

覆盖四个新模块，锁住方案的关键决策不被后续改动破坏：
- utils/item_master.py   统一题目主键注册表（三命名空间互不相交 / 裸 id 必须报错）
- utils/item_stats.py    难度代理与"学生内相对目标带"（方案的关键改动点）
- utils/exposure_log.py  JSONL 曝光日志（追加写、一次推荐一行、裸键拒绝）
- utils/recommender.py   单层可解释加权排序 + 三道硬约束重排

设计原则：断言结构性契约（键存在、约束成立、单调性），数值锚点带容差，
避免数据重新生成后大面积误红。
"""

import json
import os
import sys

import pytest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from utils import item_master, item_stats, exposure_log, recommender


# ==================== item_master：统一题目主键 ====================

def test_key_roundtrip():
    """统一键 = <source>:<raw_id>，拆装必须可逆。"""
    for src, raw in [("practice", "Q027"), ("exambank", "J01"), ("examset", 12)]:
        key = item_master.make_key(src, raw)
        assert key == f"{src}:{raw}"
        assert item_master.split_key(key) == (src, str(raw))


def test_bare_id_must_raise():
    """裸 id 是"串号"的根源：注册表读取路径必须直接报错，绝不静默兜底。"""
    with pytest.raises(item_master.BareIdError):
        item_master.split_key("Q027")
    with pytest.raises(item_master.BareIdError):
        item_master.resolve("Q027")


def test_require_practice_key_source_scope():
    """练习作答口只接受 practice 源：跨库题号必须被拒（否则会"按练习库推、按考试集查"）。"""
    key, entry = item_master.require_practice_key("Q027")       # 裸 id 但属练习库 → 宽松兼容
    assert key == "practice:Q027"
    assert entry["has_content"] is True

    with pytest.raises(item_master.ItemMasterError):
        item_master.require_practice_key("examset:12")          # 考试原题号，无内容，不可作答
    with pytest.raises(item_master.ItemMasterError):
        item_master.require_practice_key("exambank:J01")        # 批改子库，不属练习口


def test_namespaces_are_disjoint():
    """三个题号命名空间两两交集必须为 0 —— 这是统一键存在的全部理由。"""
    rep = item_master.cross_namespace_report()
    assert rep["clean"] is True


def test_registry_scale():
    """注册表规模锚点：总数 = 练习库 + 16 批改库 + 考试集原始题号。

    练习库数量从题库**动态推导**（内容会持续补齐），批改库 16 固定，
    考试集题号来自脱敏演示成绩数据（data/c_exam_data.csv），随数据同步。
    """
    import csv

    from utils.question_bank import QUESTIONS

    csv_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "data", "c_exam_data.csv")
    with open(csv_path, encoding="utf-8-sig") as f:
        examset = len({str(row["question_id"]).strip() for row in csv.DictReader(f)})

    st = item_master.stats()
    assert st["by_source"]["practice"]["total"] == len(QUESTIONS)
    assert st["by_source"]["exambank"]["total"] == 16
    assert st["by_source"]["examset"]["total"] == examset
    assert st["total_items"] == len(QUESTIONS) + 16 + examset
    # 只有具备题干的题才可被推荐（考试原始题号无内容）
    assert st["recommendable"] == st["by_source"]["practice"]["with_content"] \
        + st["by_source"]["exambank"]["with_content"]
    assert all(e["has_content"] for e in item_master.recommender_candidates())


def test_registry_in_sync_with_question_bank():
    """落盘注册表必须与题库同步（防"题库加了题、注册表还是旧的"）。

    这个 bug 的真实后果：新题被推荐出去，却在提交口 404 —— 闭环断在
    最新补充的内容上，且从推荐侧完全看不出异常。
    """
    from utils.question_bank import QUESTIONS

    status = item_master.registry_status()
    assert status["stale"] is False, (
        "注册表与源数据指纹不一致，请运行 python -c \"from utils import item_master "
        "as m; m.load_registry(force=True)\" 重建")
    assert item_master.stats()["by_source"]["practice"]["total"] == len(QUESTIONS)


def test_every_bank_question_is_answerable():
    """题库里每一道题都必须能通过作答口的来源校验（否则等于不可作答）。"""
    from utils.question_bank import QUESTIONS

    bad = []
    for q in QUESTIONS:
        try:
            key, entry = item_master.require_practice_key("practice:" + str(q["id"]))
            assert entry["has_content"] is True
        except item_master.ItemMasterError as e:        # noqa: PERF203
            bad.append((q["id"], str(e)))
    assert not bad, f"以下题号无法作答：{bad[:8]}（共 {len(bad)} 道）"


def test_registry_auto_rebuilds_when_source_changes(tmp_path, monkeypatch):
    """指纹不一致时必须自动重建，而不是继续用旧注册表。"""
    monkeypatch.setattr(item_master, "_REGISTRY_PATH",
                        str(tmp_path / "item_master.json"))
    item_master.invalidate_cache()
    try:
        # 造一份"过期"注册表：指纹不符且缺少全部练习库条目
        stale = item_master.build_registry()
        stale[item_master._FINGERPRINT_KEY] = "stale-fingerprint"
        stale["items"] = {k: v for k, v in stale["items"].items()
                          if not k.startswith("practice:")}
        with open(item_master._REGISTRY_PATH, "w", encoding="utf-8") as f:
            json.dump(stale, f, ensure_ascii=False)
        item_master.invalidate_cache()

        reg = item_master.load_registry()
        from utils.question_bank import QUESTIONS
        assert reg["counts"]["practice"] == len(QUESTIONS), "应按源数据自动重建"
        assert item_master.resolve("practice:Q092") is not None
        assert item_master.registry_status()["stale"] is False
    finally:
        item_master.invalidate_cache()


# ==================== item_stats：难度代理与相对目标带 ====================

def test_difficulty_delta_ordering():
    """难度档必须单调：入门最易加分、挑战最难扣分。"""
    assert item_stats.difficulty_delta("入门") > item_stats.difficulty_delta("进阶") \
        > item_stats.difficulty_delta("挑战")


def test_access_fit_penalizes_over_hard():
    """可达性护栏：同一薄弱生，入门/进阶满分，挑战应被显著惩罚。"""
    kp, mastery = 42, 0.33
    p_easy = item_stats.estimate_p_correct(kp, "入门", mastery)["p"]
    p_hard = item_stats.estimate_p_correct(kp, "挑战", mastery)["p"]
    f_easy = item_stats.access_fit(p_easy, kp, mastery)
    f_hard = item_stats.access_fit(p_hard, kp, mastery)
    assert f_easy == 1.0
    assert f_hard < f_easy
    assert 0.0 <= f_hard < 0.5


def test_relative_band_beats_absolute_for_weak_students():
    """方案关键改动：绝对带 60–75% 对薄弱生不可达，相对带才可达。

    band_reachability 直接量化了两者的差距 —— 薄弱生(mastery<=0.4)在绝对
    带下命中率为 0，在相对带下应有可观命中率。
    """
    br = item_stats.band_reachability()
    assert br["absolute_band"] == [0.6, 0.75]
    assert br["relative_width"] == item_stats.REL_BAND_WIDTH

    weak_rows = [r for r in br["by_mastery"]
                 if r["mastery"] is not None and r["mastery"] <= 0.4]
    assert weak_rows, "缺少薄弱档样本"
    for r in weak_rows:
        assert r["abs_band_hit"] == 0.0, "绝对带对薄弱生本就不可达"
        assert r["rel_band_hit"] > 0.5, "相对带应显著更可达"


def test_relative_band_is_student_internal():
    """相对带随掌握度上移：掌握度越高，目标带整体越高。"""
    lo_w, hi_w = item_stats.relative_band(42, 0.20)
    lo_s, hi_s = item_stats.relative_band(42, 0.80)
    assert lo_w < lo_s and hi_w < hi_s
    assert 0.0 <= lo_w < hi_w <= 1.0
    assert hi_w - lo_w == pytest.approx(item_stats.REL_BAND_WIDTH, abs=1e-3)


def test_ladder_coverage_not_regressed():
    """内容供给不得回退：补齐挑战题后阶梯填充率应不低于 48%。"""
    lc = item_stats.ladder_coverage()
    assert lc["kp_total"] == 65
    assert lc["ladder_fill_rate"] >= 0.48
    assert len(lc["per_kp"]) == 65
    for kp, counts in lc["per_kp"].items():
        assert set(counts) >= {"入门", "进阶", "挑战"}


# ==================== recommender：单层加权 + 三道硬约束 ====================

def test_weights_sum_to_one():
    for name in recommender.policy_config()["policies"]:
        w = recommender.weights_for(name)
        assert set(w) == set(recommender.DEFAULT_WEIGHTS)
        assert sum(w.values()) == pytest.approx(1.0, abs=1e-6)


@pytest.fixture(scope="module")
def rec(kg):
    """一个真实学生的推荐结果（用不依赖 torch 的掌握度代理）。"""
    mastery = item_stats.student_mastery_proxy("1")
    return recommender.recommend("1", mastery, kg, limit=10,
                                 policy="weighted_v1")


def test_recommend_payload_shape(rec):
    """前端消费的所有字段都必须在契约内（缺字段会让页面静默空白）。"""
    for k in ("student_id", "policy", "policy_label", "weights", "cold_start",
              "candidate_kp_count", "candidate_item_count", "distinct_kp",
              "diversity_ok", "ladder_start", "items", "generated_at"):
        assert k in rec, f"缺少顶层字段 {k}"

    assert rec["items"], "推荐清单不应为空"
    for it in rec["items"]:
        for k in ("item_key", "score", "score_detail", "reasons", "reason",
                  "kp_id", "kp_name", "chapter", "difficulty", "stem",
                  "options", "p_hat", "seen_before"):
            assert k in it, f"推荐项缺少字段 {k}"
        # 统一键：推荐出去的一律是 practice:<id>，绝不裸 id
        assert item_master.split_key(it["item_key"])[0] == "practice"
        # 打分明细必须五项齐全且都在 [0,1]
        assert set(it["score_detail"]) == set(recommender.DEFAULT_WEIGHTS)
        assert all(0.0 <= v <= 1.0 for v in it["score_detail"].values())
        # 推荐理由必带，且至少两条（方案明确要求"可解释"）
        assert len(it["reasons"]) >= 2
        assert all(isinstance(x, str) and x.strip() for x in it["reasons"])
        assert it["reason"] == it["reasons"][0]


def test_score_is_explainable_weighted_sum(rec):
    """核心可解释性契约：总分必须等于五项打分明细的加权和。

    这是"放弃 DeepFM、改用单层加权"这一关键决策能站住的唯一依据 ——
    前端会把总分和五项明细同时展示给用户，两者对不上即等于解释失效。
    （明细与总分各自 round(4)，故留 1e-4 容差。）
    """
    w = rec["weights"]
    assert sum(w.values()) == pytest.approx(1.0, abs=1e-9)
    for it in rec["items"]:
        rebuilt = sum(w[k] * it["score_detail"][k] for k in w)
        assert abs(it["score"] - rebuilt) < 1e-4, (
            f"{it['item_key']} 总分 {it['score']} ≠ 明细加权和 {rebuilt:.6f}")
        for k, v in it["score_detail"].items():
            assert 0.0 <= v <= 1.0, f"{it['item_key']} 的 {k}={v} 越界"


def test_recommend_pool_membership(kg, rec):
    """推荐项必须真实来自候选池：练习源 + 有题干 + 该 KP 属候选薄弱 KP。

    重排是按"知识点分组"整体重排后取前 limit（KP 顺序 = 拓扑+分数优先），
    因此推荐集合**不等于**分数 Top-N —— 这是前置优先这一硬约束的必然代价，
    但候选来源必须严格合法，不得凭空注入。
    """
    mastery = {int(k): float(v) for k, v in item_stats.student_mastery_proxy("1").items()}
    pool, _reason = recommender.candidate_kps(kg, mastery)
    pool_set = set(pool)

    legal = {item_master.make_key(e["source"], e["raw_id"])
             for e in item_master.recommender_candidates()}
    for it in rec["items"]:
        src, raw = item_master.split_key(it["item_key"])
        assert src == "practice"
        assert it["item_key"] in legal, "题不在可推荐内容池内（无题干或不存在）"
        assert it["kp_id"] in pool_set, "知识点不在本次召回池内"
        assert it["stem"] and it["options"]


def test_recommend_prereq_constraint(rec, kg):
    """硬约束①：前置先修必须排在所有后继之前（0 违规）。"""
    chk = recommender.check_constraints(rec, kg)
    assert chk["prereq_ok"] is True, chk["prereq_violations"]
    assert chk["prereq_violations"] == []


def _forced_run_violations(items, kg):
    """校验「同 KP 连排超限」是否确属先修强制。

    在完整重排序列上逐题推进：某题使同一 KP 连排超过 MAX_SAME_KP_RUN 时，
    若此时仍存在其它「先修已排空且有剩余题」的 KP，则说明重排本可换人，
    属于可优化的破例，记一次违规。
    """
    remaining = {}
    for it in items:
        remaining[it["kp_id"]] = remaining.get(it["kp_id"], 0) + 1
    violations, last, run = [], None, 0
    for idx, it in enumerate(items):
        kp = it["kp_id"]
        run = run + 1 if kp == last else 1
        if run > recommender.MAX_SAME_KP_RUN:
            ready = [cand for cand, left in remaining.items()
                     if left > 0 and cand != kp
                     and all(remaining.get(anc, 0) == 0
                             for anc in set(kg.get_prerequisites_closure(cand)))]
            if ready:
                violations.append((idx, kp, sorted(ready)))
        remaining[kp] -= 1
        last = kp
    return violations


def test_recommend_same_kp_run_and_diversity(rec, kg):
    """硬约束②③：同 KP 连排不超过 2（破例须为先修强制）；知识点多样性达标。"""
    full = recommender.recommend("1", item_stats.student_mastery_proxy("1"), kg,
                                 limit=max(rec["candidate_item_count"], 10),
                                 policy="weighted_v1")
    assert _forced_run_violations(full["items"], kg) == []
    assert rec["distinct_kp"] >= min(recommender.MIN_DISTINCT_KP, rec["candidate_kp_count"])
    assert rec["diversity_ok"] is True


def test_rerank_hard_invariants_across_students(kg):
    """跨学生回归：先修序**永不**可被破坏；同 KP 连排只在约束强制时破例。

    背景（真实缺陷）：补题前每个 KP 只有 1~2 道题，重排把 KP 分块拼接后
    "块内连排"很少发生。补到每 KP 3~5 道后，块内连排从个别学生扩散到多数
    学生——因为约束语义是「某 KP 的全部题都要排在其全部后继之前」，事后把
    题换到别的块必然跨越后继块，随后的先修修复又把题推回原位。现已改为
    **带约束的交错合并**（见 recommender._rerank）。

    破例为何仍存在（结构性）：候选池由「薄弱 KP + 其未就绪的前置」组成，
    因此常呈「一个根 KP + 其下游一大片」的形态。当根 KP 是全部其他候选的
    祖先时，它未排空就没人可选，前几题必然同 KP —— 此时前置优先于多样性
    （方案既定：先修不可被多样性 trade-off）。本测试据此断言：

    1) 先修序与多样性是**绝对**不变量（任何学生都不得违反）；
    2) 连排破例的 KP 必须是其余候选 KP 的祖先（即破例确属强制，而非重排偷懒）。
    """
    students = [str(i) for i in range(1, 41)]
    for sid in students:
        mastery = item_stats.student_mastery_proxy(sid)
        rec = recommender.recommend(sid, mastery, kg, limit=10, policy="weighted_v1")
        chk = recommender.check_constraints(rec, kg)

        assert chk["prereq_ok"], (
            f"学生 {sid} 出现先修违规：{chk['prereq_violations'][:3]}")
        assert chk["diversity_ok"], f"学生 {sid} 知识点多样性不足"

        # 用完整重排序列复核：连排破例必须确属「当时只有该 KP 可选」
        full = recommender.recommend(sid, mastery, kg,
                                     limit=max(rec["candidate_item_count"], 10),
                                     policy="weighted_v1")
        assert _forced_run_violations(full["items"], kg) == [], (
            f"学生 {sid} 存在可优化的同 KP 连排破例")


def test_recommend_ladder_start_levels_valid(rec):
    """难度阶梯起步档必须是三档之一，且覆盖所有候选 KP。"""
    assert rec["ladder_start"], "应给出起步档"
    assert set(rec["ladder_start"].values()) <= {"入门", "进阶", "挑战"}
    assert len(rec["ladder_start"]) == rec["candidate_kp_count"]


def test_recommend_is_deterministic(kg):
    """同输入必须同输出（否则离线回放与线上看到的东西对不上）。"""
    mastery = item_stats.student_mastery_proxy("1")
    a = recommender.recommend("1", mastery, kg, limit=10, policy="weighted_v1")
    b = recommender.recommend("1", mastery, kg, limit=10, policy="weighted_v1")
    assert [x["item_key"] for x in a["items"]] == [x["item_key"] for x in b["items"]]
    assert [x["score"] for x in a["items"]] == [x["score"] for x in b["items"]]


def test_cold_start_falls_back_to_profile(kg):
    """冷启动（无个体画像）不得抛错，应明确标记 cold_start。"""
    r = recommender.recommend("999999", None, kg, limit=5, policy="weighted_v1",
                              class_mastery=None)
    assert r["cold_start"] is True
    assert r["items"]


# ==================== exposure_log：JSONL 追加写 ====================

@pytest.fixture
def tmp_log(tmp_path, monkeypatch):
    """把日志重定向到临时目录，绝不污染 data/exposure_log.jsonl。"""
    p = tmp_path / "exposure_log.jsonl"
    monkeypatch.setattr(exposure_log, "LOG_PATH", str(p))
    return p


def test_exposure_refuses_bare_id(tmp_log):
    with pytest.raises(item_master.BareIdError):
        exposure_log.log_exposure("1", "practice", "weighted_v1", ["Q027"])
    assert not tmp_log.exists(), "校验失败不应留下半条记录"


def test_exposure_appends_one_line_per_call(tmp_log):
    r1 = exposure_log.log_exposure("1", "practice_recommend", "weighted_v1",
                                   ["practice:Q027", "practice:Q028"])
    r2 = exposure_log.log_exposure("2", "practice_recommend", "weighted_v1",
                                   ["practice:Q031"])
    assert r1["written"] == 2 and r2["written"] == 1

    lines = [json.loads(x) for x in tmp_log.read_text(encoding="utf-8").splitlines() if x.strip()]
    assert len(lines) == 2                                  # 追加写，不覆盖
    assert lines[0]["sid"] == "1"
    assert lines[0]["items"] == ["practice:Q027", "practice:Q028"]
    assert lines[0]["rank"] == [1, 2]
    assert lines[0]["batch"] and lines[0]["batch"] != lines[1]["batch"]

    st = exposure_log.stats()
    assert st["lines"] == 2
    assert st["scenes"] == {"practice_recommend": 2}
    assert st["students"] == 2


def test_exposure_query_and_counts(tmp_log):
    exposure_log.log_exposure("1", "practice_recommend", "weighted_v1",
                              ["practice:Q027", "practice:Q027"])
    exposure_log.log_exposure("2", "practice_click", "weighted_v1",
                              ["practice:Q027"])

    assert len(exposure_log.query(student_id="1")) == 1
    assert len(exposure_log.query(scene="practice_click")) == 1
    counts = exposure_log.exposure_counts("1")
    assert counts.get("practice:Q027") == 2                 # 同一次推荐内的重复也计入


def test_exposure_empty_items_noop(tmp_log):
    assert exposure_log.log_exposure("1", "practice", "weighted_v1", [])["written"] == 0
    assert not tmp_log.exists()


# ==================== 离线回放报告（替代 A/B） ====================

def test_replay_report_contract():
    """从专用合成样本生成报告，避免依赖本地旧文件。"""
    from tests.replay_eval import run
    rep = json.loads(json.dumps(run(), allow_nan=False))
    assert rep["source"] == "synthetic"
    assert rep["label_reliability"]["pools"] > 0
    for policy in rep["policies"].values():
        assert policy["evaluated_students"] == rep["students_available"] > 0

    for k in ("generated_at", "k", "seed", "label_reliability", "policies", "caveat"):
        assert k in rep

    # 三个对照策略必须都在，且主判据 targeting_gain 可用
    assert {"random_baseline", "rule_baseline", "weighted_v1"} <= set(rep["policies"])
    for name, p in rep["policies"].items():
        assert "targeting_gain" in p, f"{name} 缺少主判据 targeting_gain"

    # 标签噪声结论必须被记录（这是"弱项召回降级为参考"的依据）
    lr = rep["label_reliability"]
    assert "label_noise_floor" in lr and "verdict" in lr
    assert 0.0 <= lr["split_half_r"] <= 1.0

    # 规则策略应优于随机（这是方案成立的最低限度证据）
    assert rep["policies"]["rule_baseline"]["targeting_gain"] > \
        rep["policies"]["random_baseline"]["targeting_gain"]


# ==================== 处方 → 练习闭环 ====================

def test_error_patterns_resolve_to_real_questions():
    """处方里的练习题必须挂到真实题库（可作答），且题号是统一键。

    这是"建议 → 系统"断链的修复点：原来 practices 只是文字描述。
    """
    from utils.error_patterns import get_error_patterns_resolved

    hit = 0
    for kp_id in range(1, 66):
        r = get_error_patterns_resolved(kp_id, limit=3)
        assert "practice_questions" in r and "ladder" in r
        assert r["ladder"]["counts"].keys() >= {"入门", "进阶", "挑战"}
        for p in r["practice_questions"]:
            src, raw = item_master.split_key(p["question_id"])
            assert src == "practice"
            assert p["has_question"] is True
            assert p["stem"] and p["options"]
            hit += 1
    assert hit > 80, f"可用真实练习题过少：{hit}"

    # chip 标题是学生点下去之前唯一看到的东西，必须是「可读的主题」而不是半截代码。
    # 旧实现在槽位用尽时会硬截题干首行 24 字，切出过
    # 「char s[10]; scanf("%s"」这类碎片，看起来像界面坏了。
    bad = []
    for kp_id in range(1, 66):
        for p in get_error_patterns_resolved(kp_id, limit=3)["practice_questions"]:
            t = (p.get("title") or "").strip()
            if not t or "\n" in t or len(t) > 30 or t[-1] in '([{=,;+-*/':
                bad.append((kp_id, t))
    assert not bad, f"练习标题不合规（空/超长/半截符号结尾）：{bad}"


# ==================== 学习推荐 v3：学习补丁卡 ====================
# 动机：旧版推荐只有「错因名 + 一句陈述」，偏理论、读完记不住。
# 新版要求每个知识点都有一张补丁卡（人话 / 陷阱 / 口诀 / ❌✅ 对照 / 真题），
# 且真题必须是题库原文，不得改写、不得与下方练习题重复。

def test_study_kit_covers_every_kp_with_real_exam():
    """全部知识点都要有补丁卡，且「考场长这样」一定是题库原文。"""
    from utils.study_kit import KITS, build_kit
    from utils.question_bank import QUESTIONS

    by_id = {q["id"]: q for q in QUESTIONS}
    kp_ids = sorted({int(q["kp_id"]) for q in QUESTIONS})

    missing = [k for k in kp_ids if k not in KITS]
    assert not missing, f"这些知识点还没有预置口诀：{missing}"

    for kp in kp_ids:
        kit = build_kit(kp)
        assert kit["source"] == "curated", f"KP{kp} 走了派生兜底"
        for slot in ("say", "trap", "mnemonic"):
            assert (kit.get(slot) or "").strip(), f"KP{kp} 缺 {slot}"
        assert kit["demo"].get("bad") and kit["demo"].get("good"), f"KP{kp} 缺 ❌✅ 对照"
        # 口诀必须短到能背，且不能带换行（会破坏卡片排版）
        assert len(kit["mnemonic"]) <= 30, f"KP{kp} 口诀过长：{kit['mnemonic']}"
        assert "\n" not in kit["mnemonic"], f"KP{kp} 口诀含换行"
        # 真题必须是题库原文（可逐字核对），不是模型编的题
        ex = kit["exam"]
        assert ex, f"KP{kp} 没有真题可展示"
        assert by_id[ex["question_id"]]["stem"].strip() == ex["stem"], \
            f"KP{kp} 展示的真题与题库原文不一致：{ex['question_id']}"


def test_kit_exam_not_duplicated_with_practice_chips():
    """只要该 KP 还有多余的题，同一道题就不该既当「真题长这样」又当「现在就练」。

    题量不够时（题库里该 KP 恰好只有那几道）允许重复——此时无题可挑，
    宁可重复也不留空，这一点由下面的 pool 大小判断如实放行。
    """
    from utils.error_patterns import get_error_patterns_resolved
    from utils.item_master import split_key
    from utils.question_bank import QUESTIONS

    pool = {}
    for q in QUESTIONS:
        pool[int(q["kp_id"])] = pool.get(int(q["kp_id"]), 0) + 1

    dup, no_choice = [], []
    for kp_id in range(1, 66):
        r = get_error_patterns_resolved(kp_id, limit=3)
        kit = r.get("kit") or {}
        if not kit.get("exam"):
            continue
        used = {split_key(p["question_id"])[1]
                for p in r["practice_questions"] if p.get("question_id")}
        if kit["exam"]["question_id"] in used:
            if pool.get(kp_id, 0) > len(used):
                dup.append(kp_id)          # 还有别的题却不换 → 真的有问题
            else:
                no_choice.append(kp_id)    # 题库就这么几道 → 允许重复
    assert not dup, f"这些 KP 明明还有别的题，真题却与练习题重复：{dup}"
    assert len(no_choice) < 65, "所有 KP 都无题可挑，去重逻辑可能整体失效"


def test_error_patterns_cover_every_kp_no_boilerplate():
    """65 个知识点必须全部预置错法，不得再退回「基础概念不清」这类空话。

    背景：补丁卡把人话/口诀做具体之后，'常见错法' 里若还挂着兜底文案，
    整张卡会出现"前面很具体、后面很抽象"的割裂感——这正是旧版被诟病的点。
    """
    from utils.error_patterns import ERROR_PATTERNS, _DEFAULT_PATTERN, get_error_patterns
    from utils.question_bank import QUESTIONS

    kp_ids = sorted({int(q["kp_id"]) for q in QUESTIONS})
    missing = [k for k in kp_ids if k not in ERROR_PATTERNS]
    assert not missing, f"这些 KP 仍会退回兜底文案：{missing}"

    # 套话黑名单：出现这些词说明又退回"读完等于没读"的兜底
    BOILERPLATE = ("基础概念", "该知识点", "通用建议", "暂无")

    for kp in kp_ids:
        pat = get_error_patterns(kp)
        assert pat is not _DEFAULT_PATTERN, f"KP{kp} 命中兜底"
        assert pat["errors"] and pat["practices"], f"KP{kp} 错法/练习为空"
        for e in pat["errors"]:
            assert e.get("name") and e.get("desc"), f"KP{kp} 错法缺 desc"
            assert len(e["desc"]) >= 8, f"KP{kp} 错法描述过于笼统：{e['desc']}"
            assert not any(w in e["name"] for w in BOILERPLATE), \
                f"KP{kp} 错法名仍是套话：{e['name']}"
        for p in pat["practices"]:
            assert p.get("title"), f"KP{kp} 练习槽位缺标题"
            assert p.get("difficulty") in ("入门", "进阶", "挑战"), \
                f"KP{kp} 练习难度不合法：{p}"
            assert not any(w in p["title"] for w in BOILERPLATE), \
                f"KP{kp} 练习标题仍是套话：{p['title']}"


def test_kit_is_additive_not_breaking():
    """补丁卡是纯新增字段：旧字段一个都不能少，删掉 kit 也不影响既有消费方。"""
    from utils.error_patterns import get_error_patterns_resolved

    r = get_error_patterns_resolved(49, limit=3)
    for legacy in ("errors", "practices", "practice_questions", "ladder"):
        assert legacy in r, f"旧字段丢失：{legacy}"
    assert "kit" in r
    # 旧字段内容仍是原样（未被子类覆盖）
    assert r["errors"] and r["practices"]
    assert r["practice_questions"][0]["has_question"] is True
