"""薄弱根因溯源 / 学习路径 图算法单元测试"""

from knowledge_graph.kg_builder import KnowledgeGraph
from utils.analysis import build_root_cause_analysis, build_learning_path


def test_prerequisites_closure(kg):
    """44(指针与数组) 的前置闭包应包含其全部祖先（42,43,36 及更上游），不含自身"""
    closure = kg.get_prerequisites_closure(44)
    assert 44 not in closure
    assert 42 in closure    # 指针概念
    assert 43 in closure    # 指针引用
    assert 36 in closure    # 一维数组


def test_prerequisites_closure_basic(kg):
    """基础链: 1→2→3→5，故 5 的闭包含 1,2,3,4"""
    closure = kg.get_prerequisites_closure(5)
    assert 1 in closure
    assert 2 in closure
    assert 3 in closure
    assert 4 in closure


def test_descendants(kg):
    """1(C语言概述) 的后继应包含 2 及所有间接后继"""
    desc = kg.get_descendants(1)
    assert 2 in desc
    assert 1 not in desc


def test_induced_subgraph(kg):
    """诱导子图只保留两端都在集合内的边"""
    edges = kg.build_induced_subgraph([1, 2, 3, 5])
    # 2 的前置是 1，3 的前置是 2，5 的前置是 3,4（4 不在集合内）
    assert (1, 2) in edges
    assert (2, 3) in edges
    assert (3, 5) in edges
    assert (4, 5) not in edges  # 4 不在集合内


def test_topological_sort(kg):
    """拓扑序必须满足：任一边 source→target，source 先于 target"""
    kps = [1, 2, 3, 5, 42, 43, 44]
    order = kg.topological_sort(kps)
    assert order is not None
    pos = {kp: i for i, kp in enumerate(order)}
    for u, v in kg.build_induced_subgraph(kps):
        assert pos[u] < pos[v], f"前置 {u} 应排在 {v} 之前"


def test_analyze_weak_roots(kg):
    """链式薄弱：1→2→3 均薄弱时，根因应为最上游的 1"""
    mastery = {k: 0.5 for k in range(1, 66)}
    for k in (1, 2, 3):
        mastery[k] = 0.2  # 链式薄弱
    weak = [k for k, m in mastery.items() if m < 0.4]
    result = kg.analyze_weak_roots(mastery, weak, threshold=0.4)

    root_ids = [r["kp_id"] for r in result["roots"]]
    assert root_ids == [1]   # 只有最上游的 1 是根因
    assert 2 not in root_ids  # 2 的前置 1 薄弱 → 非根因
    assert 3 not in root_ids  # 3 的前置链含 1 → 非根因

    # 根因 1 应影响 2、3（传导链）
    root1 = next(r for r in result["roots"] if r["kp_id"] == 1)
    impacted_ids = {w["kp_id"] for w in root1["impacted_weak_kps"]}
    assert impacted_ids == {2, 3}
    # 传导链完整性：chain 首尾正确
    for w in root1["impacted_weak_kps"]:
        assert w["chain"][0] == 1
        assert w["chain"][-1] == w["kp_id"]


def test_analyze_weak_roots_independent(kg):
    """独立薄弱：前置链全部掌握良好时，自身即为根因"""
    mastery = {k: 0.5 for k in range(1, 66)}
    mastery[65] = 0.2  # 仅 typedef与位域 薄弱，其前置链(54,16,11,...)均掌握良好
    weak = [k for k, m in mastery.items() if m < 0.4]
    result = kg.analyze_weak_roots(mastery, weak, threshold=0.4)
    root_ids = [r["kp_id"] for r in result["roots"]]
    assert 65 in root_ids
    # 无受影响下游薄弱点
    root65 = next(r for r in result["roots"] if r["kp_id"] == 65)
    assert root65["impact"] == 0


def test_analyze_weak_roots_foundation_affects_all(kg):
    """根基薄弱波及下游：1 薄弱时，下游薄弱点(42指针)不再算独立根因"""
    mastery = {k: 0.5 for k in range(1, 66)}
    mastery[1] = 0.2
    mastery[42] = 0.2  # 42 的前置闭包含 1（薄弱）→ 受其波及
    weak = [k for k, m in mastery.items() if m < 0.4]
    result = kg.analyze_weak_roots(mastery, weak, threshold=0.4)
    root_ids = [r["kp_id"] for r in result["roots"]]
    assert root_ids == [1]
    # 1 影响到了 42（传导链 1 → ... → 42）
    root1 = result["roots"][0]
    impacted_ids = {w["kp_id"] for w in root1["impacted_weak_kps"]}
    assert 42 in impacted_ids
    chain42 = next(w for w in root1["impacted_weak_kps"] if w["kp_id"] == 42)
    assert chain42["chain"][-1] == 42


def test_build_learning_path(kg):
    """学习路径：指针链 42→43→44 步骤严格满足前置先于后继"""
    mastery = {k: 0.5 for k in range(1, 66)}
    for k in (42, 43, 44):
        mastery[k] = 0.2
    result = build_learning_path(kg, mastery)

    assert result["total_steps"] == 3
    pos = {p["kp_id"]: p["step"] for p in result["path"]}
    assert pos[42] < pos[43] < pos[44]
    # 42 无薄弱前置 → 根源前置；43/44 有薄弱前置 → 薄弱环节
    roles = {p["kp_id"]: p["role"] for p in result["path"]}
    assert "前置薄弱候选" in roles[42]
    assert "薄弱环节" in roles[43]
    assert "薄弱环节" in roles[44]
    # 图数据：layer 不变量（边 source→target 需 layer[source] < layer[target]）
    layers = {n["id"]: n["layer"] for n in result["graph"]["nodes"]}
    for e in result["graph"]["edges"]:
        assert layers[e["source"]] < layers[e["target"]]


def test_build_learning_path_no_weak(kg):
    """无薄弱点时返回空路径"""
    mastery = {k: 0.8 for k in range(1, 66)}
    result = build_learning_path(kg, mastery)
    assert result["total_steps"] == 0
    assert result["path"] == []


def test_learning_path_keeps_association_through_intermediate_node(kg):
    """42→43→44 中 43 为一般，路径仍需先学 42，再学 44。"""
    for intermediate in (.5, .6):
        mastery = {42: .3, 43: intermediate, 44: .1}
        roots = build_root_cause_analysis(kg, mastery)
        result = build_learning_path(kg, mastery)
        assert roots["root_count"] == result["root_count"] == 1
        assert [(p["kp_id"], p["layer"]) for p in result["path"]] == [(42, 0), (44, 1)]
        assert result["graph"]["edges"] == [
            {"source": 42, "target": 44, "chain": [42, 43, 44]}
        ]


def test_learning_path_stops_at_mastered_or_missing_intermediate(kg):
    for mastery in ({42: .3, 43: .61, 44: .1}, {42: .3, 44: .1}):
        result = build_learning_path(kg, mastery)
        assert build_root_cause_analysis(kg, mastery)["root_count"] == result["root_count"] == 2
        assert all(p["layer"] == 0 for p in result["path"])
        assert result["graph"]["edges"] == []


def test_practice_targets_match_available_questions(kg):
    path = build_learning_path(kg, {k: .2 for k in kg.nodes})
    for step in path["stages"]:
        for practice in step["stages"][1:3]:
            assert practice["target_correct"] == len(practice["questions"]) <= 2
            assert all(q["question_id"] for q in practice["questions"])
