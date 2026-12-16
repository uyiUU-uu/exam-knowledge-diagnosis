"""
薄弱根因溯源 / 个性化学习路径 编排模块
================================
薄封装 KnowledgeGraph 的图算法，供 API 层直接调用，
返回可直接给前端渲染的结构化数据。

边方向约定：前置知识点 → 后继知识点（"学前置才能学后继"）。
"""

from math import isfinite
from typing import Dict, List

from knowledge_graph.kg_builder import KnowledgeGraph

WEAK_THRESHOLD = 0.4  # 掌握度 < 0.4 视为薄弱（与前端状态口径一致）
MASTERED_THRESHOLD = 0.6


def mastery_scores(kp_ids, values) -> Dict[int, float]:
    """按接口返回的四位小数判定，避免阈值附近的状态、人数和处方不一致。"""
    return {int(k): round(float(v), 4) for k, v in zip(kp_ids, values, strict=True)}


def mastery_level(score: float) -> str:
    if score < WEAK_THRESHOLD:
        return "薄弱"
    return "掌握" if score > MASTERED_THRESHOLD else "一般"


def _collect_weak_ids(kg: KnowledgeGraph, mastery_map: Dict[int, float],
                      threshold: float = WEAK_THRESHOLD) -> List[int]:
    """收集薄弱知识点ID（掌握度 < 阈值，按掌握度升序）"""
    weak = [kp_id for kp_id, m in mastery_map.items() if kp_id in kg.nodes and isfinite(m) and m < threshold]
    weak.sort(key=lambda k: mastery_map[k])
    return weak


def build_root_cause_analysis(kg: KnowledgeGraph, mastery_map: Dict[int, float],
                              threshold: float = WEAK_THRESHOLD) -> Dict:
    """薄弱根因分析：定位传导链最上游的薄弱根因"""
    weak_ids = _collect_weak_ids(kg, mastery_map, threshold)
    if not weak_ids:
        return {"roots": [], "total_weak": 0, "root_count": 0}

    analysis = kg.analyze_weak_roots(mastery_map, weak_ids, threshold)

    # 为每个根因补充名称与章节信息（chain 中的节点名）
    for root in analysis["roots"]:
        root["kp_name"] = kg.get_kp_name(root["kp_id"])
        root["chapter"] = kg.nodes[root["kp_id"]].chapter
        for impacted in root["impacted_weak_kps"]:
            impacted["kp_name"] = kg.get_kp_name(impacted["kp_id"])
            impacted["chain_names"] = [kg.get_kp_name(c) for c in impacted["chain"]]

    return analysis


def build_learning_path(kg: KnowledgeGraph, mastery_map: Dict[int, float],
                        threshold: float = WEAK_THRESHOLD) -> Dict:
    """
    个性化学习路径规划：对薄弱点集合做拓扑排序，
    严格保证"前置先于后继"，并按最长路径分层供 DAG 可视化。
    返回 4 阶段阶梯结构：学习材料 → 基础练习 → 巩固练习 → 达标条件。
    """
    weak_ids = _collect_weak_ids(kg, mastery_map, threshold)
    if not weak_ids:
        return {"total_steps": 0, "root_count": 0, "path": [], "graph": {"nodes": [], "edges": []}, "stages": []}

    # 1. 溯源与路径共享前置链。保留中间掌握度一般的依赖，若中间还有
    #    薄弱点则由分段路径表达，避免为每对祖先和后代重复画边。
    weak_set = set(weak_ids)
    paths = kg.weak_paths(mastery_map, weak_ids, MASTERED_THRESHOLD)
    edges = [edge for edge, chain in paths.items() if weak_set.isdisjoint(chain[1:-1])]
    roots = weak_set - {target for _, target in edges}

    # 2. 在薄弱点之间的关联图上做拓扑排序。
    order = kg.topological_sort(weak_ids, edges)
    if order is None:
        order = sorted(weak_ids, key=lambda k: mastery_map[k])

    # 3. 分层：layer = 到该点的最长路径长度（源点 layer=0）
    children = {nid: [] for nid in weak_ids}
    for u, v in edges:
        children[u].append(v)
    layer = {nid: 0 for nid in weak_ids}
    for u in order:
        for v in children[u]:
            layer[v] = max(layer[v], layer[u] + 1)

    # 4. 组装路径步骤（保持兼容）
    path = []
    for step, kp_id in enumerate(order, start=1):
        is_root = kp_id in roots
        path.append({
            "step": step,
            "kp_id": kp_id,
            "kp_name": kg.get_kp_name(kp_id),
            "chapter": kg.nodes[kp_id].chapter,
            "difficulty": kg.nodes[kp_id].difficulty,
            "mastery": round(float(mastery_map.get(kp_id, 0.0)), 4),
            "role": "前置薄弱候选（建议先复测）" if is_root else "薄弱环节（重点突破）",
            "layer": layer[kp_id],
        })

    # 5. 组装 DAG 图数据
    graph_nodes = []
    for kp_id in weak_ids:
        graph_nodes.append({
            "id": kp_id,
            "name": kg.get_kp_name(kp_id),
            "mastery": round(float(mastery_map.get(kp_id, 0.0)), 4),
            "is_root": kp_id in roots,
            "layer": layer[kp_id],
            "difficulty": kg.nodes[kp_id].difficulty,
        })
    graph_edges = [{"source": u, "target": v, "chain": paths[u, v]} for u, v in edges]

    # 6. 新增：按拓扑顺序为每个薄弱点生成 4 阶段阶梯
    from utils.study_kit import build_kit
    from utils.error_patterns import resolve_practices

    stages = []
    for kp_id in order:
        kp_name = kg.get_kp_name(kp_id)
        mastery = round(float(mastery_map.get(kp_id, 0.0)), 4)

        # 阶段 1：学习材料
        kit = build_kit(kp_id)
        material = {
            "type": "material",
            "name": "学习材料",
            "kp_id": kp_id,
            "kp_name": kp_name,
            "content": {
                "say": kit.get("say", ""),
                "trap": kit.get("trap", ""),
                "mnemonic": kit.get("mnemonic", ""),
                "demo": kit.get("demo", {}),
            },
            "completed": False,
        }

        # 阶段 2：基础练习（入门）
        practices = [p for p in resolve_practices(kp_id, limit=5) if p.get("has_question")]
        basic_practices = [p for p in practices if p.get("difficulty") == "入门"][:2]
        basic = {
            "type": "practice_basic",
            "name": "基础练习",
            "kp_id": kp_id,
            "kp_name": kp_name,
            "difficulty": "入门",
            "questions": basic_practices,
            "completed": False,
            "target_correct": len(basic_practices),
        }

        # 阶段 3：巩固练习（进阶/挑战）
        advanced_practices = [p for p in practices if p.get("difficulty") in ("进阶", "挑战")][:2]
        advanced = {
            "type": "practice_advanced",
            "name": "巩固练习",
            "kp_id": kp_id,
            "kp_name": kp_name,
            "difficulty": "进阶/挑战",
            "questions": advanced_practices,
            "completed": False,
            "target_correct": len(advanced_practices),
        }

        # 阶段 4：达标条件
        target = {
            "type": "target",
            "name": "达标条件",
            "kp_id": kp_id,
            "kp_name": kp_name,
            "mastery_threshold": 0.7,
            "current_mastery": mastery,
            "completed": mastery >= 0.7,
        }

        stages.append({
            "kp_id": kp_id,
            "kp_name": kp_name,
            "chapter": kg.nodes[kp_id].chapter,
            "is_root": kp_id in roots,
            "layer": layer[kp_id],
            "stages": [material, basic, advanced, target],
        })

    return {
        "total_steps": len(order),
        "root_count": len(roots),
        "path": path,
        "graph": {"nodes": graph_nodes, "edges": graph_edges},
        "stages": stages,
    }
