"""知识图谱动态增删（节点/边）+ 持久化 单元测试"""

import os
import tempfile

from knowledge_graph.kg_builder import KnowledgeGraph, KnowledgePoint


def _build_kg():
    kg = KnowledgeGraph()
    kg.build_graph()
    return kg


def test_next_id():
    kg = _build_kg()
    assert kg.next_id() == 66  # 65 个内置节点后下一个 ID 是 66


def test_add_node_updates_max_id():
    kg = _build_kg()
    kg.add_node(KnowledgePoint(id=66, name="测试知识点", chapter="测试章节",
                               difficulty=0.5, prerequisites=[1, 2]))
    kg._build_adjacency_matrix()
    assert kg.max_id == 66
    assert len(kg.nodes) == 66
    assert kg.adjacency_matrix.shape == (67, 67)
    assert kg.nodes[66].prerequisites == [1, 2]
    # 新节点的前置关系已进入矩阵
    assert kg.adjacency_matrix[1][66] > 0


def test_remove_node_cleans_references():
    kg = _build_kg()
    assert kg.remove_node(1) is True
    assert 1 not in kg.nodes
    # 其他节点不再引用 1
    for kp in kg.nodes.values():
        assert 1 not in kp.prerequisites
    # 删除非最大节点后 max_id 保持不变（ID 不连续）
    assert kg.max_id == 65
    # 矩阵尺寸仍覆盖 max_id
    assert kg.adjacency_matrix.shape == (66, 66)
    assert kg.remove_node(999) is False


def test_add_remove_edge():
    kg = _build_kg()
    assert kg.add_edge(1, 2) is False   # 已存在
    assert kg.add_edge(10, 40) is True  # 10 → 40 原本无依赖
    assert kg.add_edge(10, 40) is False # 重复
    assert kg.add_edge(7, 7) is False   # 自环
    assert kg.add_edge(999, 2) is False # 节点不存在
    assert 10 in kg.nodes[40].prerequisites
    # 删除
    assert kg.remove_edge(10, 40) is True
    assert 10 not in kg.nodes[40].prerequisites
    assert kg.remove_edge(10, 40) is False


def test_add_edge_rejects_cycle():
    """加边成环必须被拒绝：5 的前置含 3，再加 5→3 会形成 3→5→3 环"""
    kg = _build_kg()
    assert 3 in kg.nodes[5].prerequisites
    assert kg.add_edge(5, 3) is False  # 会成环，拒绝
    assert 5 not in kg.nodes[3].prerequisites


def test_adjacency_follows_dependencies_instead_of_node_numbers():
    """动态加边后，编号逆序的链与正序链应具有相同的衰减规律。"""
    kg = KnowledgeGraph()
    for nid in (2, 4, 6, 8):
        kg.add_node(KnowledgePoint(nid, f"节点{nid}", "测试", .5))
    for pre, post in ((2, 8), (8, 6), (6, 4)):
        assert kg.add_edge(pre, post)
    assert kg.adjacency_matrix[2, 4] == .25
    assert kg.adjacency_matrix[4, 2] == 0
    assert kg.add_edge(2, 6)
    assert kg.adjacency_matrix[2, 4] == .5
    assert kg.remove_edge(6, 4)
    assert kg.adjacency_matrix[2, 4] == 0


def test_save_load_roundtrip():
    kg = _build_kg()
    kg.add_node(KnowledgePoint(id=66, name="动态新增", chapter="测试",
                               difficulty=0.4, prerequisites=[44]))
    kg.add_edge(10, 40)

    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "kg_state.json")
        kg.save_to_file(path)

        kg2 = KnowledgeGraph()
        assert kg2.load_from_file(path) is True
        assert len(kg2.nodes) == 66
        assert kg2.max_id == 66
        assert kg2.adjacency_matrix.shape == (67, 67)
        assert kg2.nodes[66].name == "动态新增"
        assert 10 in kg2.nodes[40].prerequisites
        assert 44 in kg2.nodes[66].prerequisites


def test_edit_then_graph_algorithms_still_work():
    """动态编辑后图算法（拓扑排序/根因分析）不应报错"""
    kg = _build_kg()
    kg.add_node(KnowledgePoint(id=66, name="动态新增", chapter="测试",
                               difficulty=0.4, prerequisites=[44]))
    kg.add_edge(10, 40)
    assert kg.topological_sort(list(kg.nodes.keys())) is not None

    mastery = {k: 0.8 for k in kg.nodes}
    mastery[66] = 0.2
    weak = [k for k, m in mastery.items() if m < 0.4]
    result = kg.analyze_weak_roots(mastery, weak, threshold=0.4)
    assert result["total_weak"] >= 1
    # 新节点 66 的前置 44 不薄弱 → 66 自身是根因
    assert 66 in [r["kp_id"] for r in result["roots"]]
