"""知识图谱构建单元测试"""

from collections import deque


def test_node_count(kg):
    assert len(kg.nodes) == 65


def test_chapter_count(kg):
    assert len(kg.get_all_chapters()) == 12


def test_prerequisite_edge_count(kg):
    total = sum(len(kp.prerequisites) for kp in kg.nodes.values())
    assert total == 121


def test_adjacency_shape(kg):
    assert kg.adjacency_matrix.shape == (66, 66)


def test_adjacency_diagonal_is_one(kg):
    # 每个知识点与自身关联
    for i in range(1, 66):
        assert kg.adjacency_matrix[i][i] == 1.0


def test_graph_is_acyclic(kg):
    """知识图谱前置关系必须是无环 DAG（Kahn 拓扑排序应成功）"""
    in_degree = {kid: len(kp.prerequisites) for kid, kp in kg.nodes.items()}
    adj = {kid: [] for kid in kg.nodes}
    for kid, kp in kg.nodes.items():
        for p in kp.prerequisites:
            adj[p].append(kid)

    queue = deque([kid for kid, d in in_degree.items() if d == 0])
    visited = 0
    while queue:
        cur = queue.popleft()
        visited += 1
        for nxt in adj[cur]:
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                queue.append(nxt)
    assert visited == 65, f"图存在环或不可达节点，仅访问 {visited}/65"


def test_indirect_prerequisite_propagation(kg):
    """间接前置传播：1→2→3，则 1 与 3 存在间接关联且权重 < 1"""
    # 链: 1(C语言概述) -> 2(程序结构) -> 3(标识符)
    assert kg.adjacency_matrix[1][3] > 0
    assert kg.adjacency_matrix[1][3] < 1.0


def test_related_excludes_self(kg):
    related = kg.get_related_knowledge_points(44, top_k=5)
    ids = [rid for rid, _ in related]
    assert 44 not in ids
    # 按关联度降序
    weights = [w for _, w in related]
    assert weights == sorted(weights, reverse=True)


def test_pointer_chapter_relations(kg):
    """指针链: 42→43→44，且 44 的前置包含 43 与 36"""
    assert 43 in kg.nodes[44].prerequisites
    assert 36 in kg.nodes[44].prerequisites
    assert 42 in kg.nodes[43].prerequisites


def test_chapter_grouping(kg):
    for chapter in kg.get_all_chapters():
        kps = kg.get_kp_by_chapter(chapter)
        assert len(kps) > 0
        # 同章知识点确实都属于该章
        assert all(kg.nodes[k].chapter == chapter for k in kps)


def test_to_dict_structure(kg):
    data = kg.to_dict()
    assert len(data['nodes']) == 65
    # 边数 = 前置关系数
    assert len(data['edges']) == 121
    # 每个节点有 id/name/chapter/difficulty/prerequisites
    node = data['nodes'][0]
    for key in ('id', 'name', 'chapter', 'difficulty', 'prerequisites'):
        assert key in node
