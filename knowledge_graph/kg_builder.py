"""
C语言知识图谱构建模块
================================
功能：
1. 定义C语言知识点（65个节点，12个章节）
2. 标注知识点之间的前置依赖关系
3. 提供图谱查询接口
4. 生成知识点关联矩阵（含间接前置传播）
"""

import json
import numpy as np
from typing import Dict, List, Tuple, Optional
from dataclasses import dataclass, field


@dataclass
class KnowledgePoint:
    """单个知识点"""
    id: int                    # 知识点编号
    name: str                  # 知识点名称
    chapter: str               # 所属章节
    difficulty: float          # 难度系数 0-1
    prerequisites: List[int] = field(default_factory=list)  # 前置知识点ID列表
    description: str = ""      # 知识点描述


class KnowledgeGraph:
    """C语言知识图谱（支持动态增删节点/边 + 持久化）"""

    def __init__(self):
        self.nodes: Dict[int, KnowledgePoint] = {}
        self.adjacency_matrix = None  # 知识点关联矩阵
        self.max_id = 0               # 当前最大知识点ID（决定矩阵/嵌入维度）

    def add_node(self, kp: KnowledgePoint):
        """添加知识点节点（自动更新 max_id）"""
        self.nodes[kp.id] = kp
        self.max_id = max(self.max_id, kp.id)

    def next_id(self) -> int:
        """分配下一个可用知识点ID"""
        return self.max_id + 1

    def add_edge(self, pre_id: int, post_id: int) -> bool:
        """添加前置依赖关系：pre_id 是 post_id 的前置。成功返回 True

        会拒绝：节点不存在 / 自环 / 已存在 / 会形成环路（保持 DAG）。
        """
        if pre_id not in self.nodes or post_id not in self.nodes:
            return False
        if pre_id == post_id:
            return False  # 禁止自环
        if pre_id in self.nodes[post_id].prerequisites:
            return False  # 已存在
        # 环路检测：若 post 已可到达 pre，再加 pre→post 会成环
        if pre_id in self.get_descendants(post_id):
            return False
        self.nodes[post_id].prerequisites.append(pre_id)
        self._build_adjacency_matrix()
        return True

    def remove_edge(self, pre_id: int, post_id: int) -> bool:
        """删除前置依赖关系。成功返回 True"""
        if post_id not in self.nodes:
            return False
        if pre_id not in self.nodes[post_id].prerequisites:
            return False
        self.nodes[post_id].prerequisites.remove(pre_id)
        self._build_adjacency_matrix()
        return True

    def remove_node(self, kp_id: int) -> bool:
        """删除知识点节点：同时移除其他节点对其的前置引用。成功返回 True"""
        if kp_id not in self.nodes:
            return False
        del self.nodes[kp_id]
        for kp in self.nodes.values():
            if kp_id in kp.prerequisites:
                kp.prerequisites.remove(kp_id)
        self._refresh_max_id()
        self._build_adjacency_matrix()
        return True

    def _refresh_max_id(self):
        """重新计算 max_id（删除节点后调用）"""
        self.max_id = max(self.nodes.keys()) if self.nodes else 0

    def build_graph(self):
        """构建完整的C语言知识图谱（12章 65个知识点）"""
        # 每个元组: (id, 名称, 难度, [前置知识点id列表])
        chapters = {
            # ==================== 第一章：C语言基础入门 ====================
            "C语言基础入门": [
                (1,  "C语言概述与开发环境",   0.15, []),
                (2,  "程序结构与基本语法",     0.20, [1]),
                (3,  "标识符与关键字",         0.20, [2]),
                (4,  "数据类型概述",           0.25, [2]),
                (5,  "常量与变量声明",         0.25, [3, 4]),
            ],
            # ==================== 第二章：基本数据类型 ====================
            "基本数据类型": [
                (6,  "整型(int/short/long)",  0.25, [5]),
                (7,  "浮点型(float/double)",  0.30, [5]),
                (8,  "字符型(char)",          0.25, [5]),
                (9,  "类型转换(隐式/显式)",   0.40, [6, 7, 8]),
                (10, "变量的存储类型",         0.45, [5]),
                (11, "sizeof操作符",           0.30, [6, 7, 8]),
            ],
            # ==================== 第三章：运算符与表达式 ====================
            "运算符与表达式": [
                (12, "算术运算符",             0.30, [6, 7]),
                (13, "赋值运算符",             0.30, [6, 7]),
                (14, "关系运算符",             0.35, [12]),
                (15, "逻辑运算符",             0.40, [14]),
                (16, "位运算符",               0.55, [12]),
                (17, "条件与逗号运算符",       0.45, [12, 14]),
                (18, "运算符优先级与结合性",   0.50, [12, 13, 14, 15, 16, 17]),
            ],
            # ==================== 第四章：输入输出 ====================
            "输入输出": [
                (19, "printf格式化输出",       0.35, [6, 7, 8]),
                (20, "scanf格式化输入",        0.40, [19, 6, 7, 8]),
                (21, "字符输入输出",           0.35, [8]),
                (22, "字符串输入输出",         0.45, [20]),
            ],
            # ==================== 第五章：控制结构 ====================
            "控制结构": [
                (23, "if-else条件分支",        0.30, [14, 15]),
                (24, "switch-case多分支",      0.40, [23, 16]),
                (25, "while循环",              0.35, [12, 23]),
                (26, "do-while循环",           0.40, [25]),
                (27, "for循环",                0.40, [25]),
                (28, "break与continue",        0.45, [25, 27]),
                (29, "嵌套循环与goto",         0.55, [27, 28]),
            ],
            # ==================== 第六章：函数 ====================
            "函数": [
                (30, "函数定义与声明",         0.35, [5, 12]),
                (31, "函数参数与返回值",       0.40, [30]),
                (32, "函数调用与嵌套",         0.40, [31]),
                (33, "递归函数",               0.65, [32, 27]),
                (34, "局部变量与全局变量",     0.45, [10, 30]),
                (35, "内部函数与外部函数",     0.50, [34]),
            ],
            # ==================== 第七章：数组 ====================
            "数组": [
                (36, "一维数组",               0.35, [6, 27]),
                (37, "二维数组",               0.50, [36]),
                (38, "字符数组",               0.40, [8, 36]),
                (39, "数组作为函数参数",       0.50, [36, 31]),
                (40, "数组排序算法",           0.60, [36, 27, 23]),
                (41, "数组查找算法",           0.55, [36, 23]),
            ],
            # ==================== 第八章：指针（C语言核心难点） ====================
            "指针": [
                (42, "指针的概念与声明",       0.55, [6, 10]),
                (43, "指针变量的引用",         0.60, [42]),
                (44, "指针与数组",             0.65, [43, 36]),
                (45, "指针与函数",             0.65, [43, 31]),
                (46, "字符串指针",             0.60, [43, 38]),
                (47, "指针数组与多级指针",     0.75, [44, 42]),
                (48, "动态内存分配",           0.75, [42, 35]),
                (49, "指针运算与指针常量",     0.70, [43, 44]),
            ],
            # ==================== 第九章：字符串 ====================
            "字符串": [
                (50, "字符串的定义与存储",     0.40, [38, 8]),
                (51, "字符串输入输出",         0.45, [50, 22]),
                (52, "字符串处理函数",         0.55, [50, 31]),
                (53, "字符串应用",             0.65, [52, 46]),
            ],
            # ==================== 第十章：结构体与共用体 ====================
            "结构体与共用体": [
                (54, "结构体定义与使用",       0.45, [5, 31]),
                (55, "结构体数组",             0.55, [54, 36]),
                (56, "结构体指针",             0.65, [54, 43]),
                (57, "共用体(union)",          0.60, [54, 16]),
                (58, "枚举类型(enum)",         0.45, [3, 16]),
            ],
            # ==================== 第十一章：文件操作 ====================
            "文件操作": [
                (59, "文件的打开与关闭",       0.45, [30, 34]),
                (60, "文件的读写",             0.55, [59, 21]),
                (61, "文件的格式化读写",       0.55, [59, 19, 20]),
                (62, "文件的随机读写",         0.65, [60, 48]),
            ],
            # ==================== 第十二章：预处理与高级特性 ====================
            "预处理与高级特性": [
                (63, "宏定义与文件包含",       0.40, [3, 5]),
                (64, "条件编译",               0.55, [63, 23]),
                (65, "typedef与位域",          0.50, [54, 16, 11]),
            ],
        }

        for chapter_name, points in chapters.items():
            for pid, name, diff, prereqs in points:
                self.add_node(KnowledgePoint(
                    id=pid,
                    name=name,
                    chapter=chapter_name,
                    difficulty=diff,
                    prerequisites=prereqs
                ))

        self._refresh_max_id()
        self._build_adjacency_matrix()

    def _build_adjacency_matrix(self):
        """构建知识点关联矩阵（邻接矩阵，含间接前置传播）

        矩阵尺寸 = max_id + 1：节点可能被动态删除导致 ID 不连续，
        必须覆盖最大 ID 索引（与模型 Embedding(num_kp+1) 一致）。
        """
        n = self.max_id
        self.adjacency_matrix = np.zeros((n + 1, n + 1), dtype=np.float32)

        for kp_id, kp in self.nodes.items():
            # 前置关系：前置知识点 -> 当前知识点，权重为1
            for prereq_id in kp.prerequisites:
                self.adjacency_matrix[prereq_id][kp_id] = 1.0
            # 自身关系
            self.adjacency_matrix[kp_id][kp_id] = 1.0

        # 构建传播关系（间接前置关系，权重衰减）
        # 如果A是B的前置，B是C的前置，则A间接关联C
        propagation = self.adjacency_matrix.copy()
        for i in range(1, n + 1):
            for j in range(1, n + 1):
                for k in range(1, n + 1):
                    if propagation[i][k] > 0 and propagation[k][j] > 0:
                        # 间接关系权重为直接关系的一半
                        propagation[i][j] = max(propagation[i][j],
                                                 propagation[i][k] * propagation[k][j] * 0.5)
        self.adjacency_matrix = propagation

    def get_related_knowledge_points(self, kp_id: int, top_k: int = 5) -> List[Tuple[int, float]]:
        """获取与某个知识点关联度最高的top_k个知识点"""
        if kp_id not in self.nodes:
            return []
        relations = self.adjacency_matrix[kp_id]
        related = [(i, float(relations[i])) for i in range(1, len(relations)) if i != kp_id and relations[i] > 0]
        related.sort(key=lambda x: x[1], reverse=True)
        return related[:top_k]

    # ==================== 图算法（薄弱根因溯源 / 学习路径规划） ====================

    def get_prerequisites_closure(self, kp_id: int) -> List[int]:
        """获取前置闭包：沿前置关系反向可达的全部祖先知识点（含多跳，不含自身）"""
        if kp_id not in self.nodes:
            return []
        visited = set()
        queue = list(self.nodes[kp_id].prerequisites)
        while queue:
            cur = queue.pop()
            if cur in visited:
                continue
            visited.add(cur)
            queue.extend(self.nodes[cur].prerequisites)
        return sorted(visited)

    def get_descendants(self, kp_id: int) -> List[int]:
        """获取后继集合：沿前置关系正向可达的全部子孙知识点（含多跳，不含自身）"""
        if kp_id not in self.nodes:
            return []
        # 正向邻接表：前置 -> 后继
        children = {}
        for nid, kp in self.nodes.items():
            for p in kp.prerequisites:
                children.setdefault(p, []).append(nid)
        visited = set()
        queue = list(children.get(kp_id, []))
        while queue:
            cur = queue.pop()
            if cur in visited:
                continue
            visited.add(cur)
            queue.extend(children.get(cur, []))
        return sorted(visited)

    def build_induced_subgraph(self, kp_ids: List[int]) -> List[Tuple[int, int]]:
        """在给定知识点集合上构建诱导子图的边列表（仅保留两端都在集合内的前置边）"""
        kp_set = set(kp_ids)
        edges = []
        for nid in kp_ids:
            if nid not in self.nodes:
                continue
            for p in self.nodes[nid].prerequisites:
                if p in kp_set:
                    edges.append((p, nid))
        return edges

    def topological_sort(self, kp_ids: List[int]) -> Optional[List[int]]:
        """
        Kahn 拓扑排序：保证任一前置先于其后继。
        若存在环返回 None（调用方需优雅降级）。
        """
        kp_set = set(kp_ids)
        in_degree = {nid: 0 for nid in kp_set}
        children = {nid: [] for nid in kp_set}
        for nid in kp_set:
            if nid not in self.nodes:
                continue
            for p in self.nodes[nid].prerequisites:
                if p in kp_set:
                    in_degree[nid] += 1
                    children.setdefault(p, []).append(nid)

        queue = [nid for nid, d in in_degree.items() if d == 0]
        order = []
        while queue:
            cur = queue.pop(0)
            order.append(cur)
            for nxt in children[cur]:
                in_degree[nxt] -= 1
                if in_degree[nxt] == 0:
                    queue.append(nxt)
        if len(order) != len(kp_set):
            return None  # 存在环
        return order

    def analyze_weak_roots(self, mastery_map: Dict[int, float],
                           weak_ids: List[int], threshold: float = 0.4,
                           mastered_threshold: float = 0.6, max_depth: int = 6) -> Dict:
        """Rank prerequisite candidates, without claiming causal attribution.

        Stop traversal at mastered or unobserved intermediate concepts. Only
        bounded, supported paths may connect two weak concepts.
        """
        from collections import deque
        W = {k for k in weak_ids if k in self.nodes and k in mastery_map
             and np.isfinite(mastery_map[k]) and mastery_map[k] < threshold}
        children = {k: [] for k in self.nodes}
        for node in self.nodes.values():
            for pre in node.prerequisites:
                if pre in children:
                    children[pre].append(node.id)
        paths = {}
        for root in sorted(W):
            queue = deque([(root, [root])])
            visited = {root}
            while queue:
                current, path = queue.popleft()
                if len(path) - 1 >= max_depth:
                    continue
                for nxt in sorted(children[current]):
                    if nxt in visited or nxt not in mastery_map:
                        continue
                    score = mastery_map[nxt]
                    if not np.isfinite(score) or score >= mastered_threshold:
                        continue
                    visited.add(nxt)
                    chain = path + [nxt]
                    if nxt in W:
                        paths[(root, nxt)] = chain
                    queue.append((nxt, chain))
        roots = [k for k in sorted(W) if not any((other, k) in paths for other in W if other != k)]
        details = []
        for root in roots:
            impacted = [{'kp_id': w, 'mastery': round(float(mastery_map[w]), 4),
                         'chain': paths[(root, w)], 'evidence_type': 'prerequisite_association'}
                        for w in W if (root, w) in paths]
            impacted.sort(key=lambda item: (item['mastery'], item['kp_id']))
            details.append({'kp_id': root, 'mastery': round(float(mastery_map[root]), 4),
                            'difficulty': self.nodes[root].difficulty, 'chapter': self.nodes[root].chapter,
                            'impact': len(impacted), 'impacted_weak_kps': impacted,
                            'interpretation': '前置薄弱候选', 'causal_claim': False})
        details.sort(key=lambda item: (-item['impact'], item['mastery'], -item['difficulty'], item['kp_id']))
        return {'roots': details, 'total_weak': len(W), 'root_count': len(details),
                'causal_claim': False, 'max_depth': max_depth,
                'note': '依据前置关系和掌握度提出复习候选；已掌握或无证据的中间节点阻断路径，需用新题复测确认。'}

    def get_all_kp_ids(self) -> List[int]:
        """获取所有知识点ID"""
        return list(self.nodes.keys())

    def get_kp_name(self, kp_id: int) -> str:
        """获取知识点名称"""
        if kp_id in self.nodes:
            return self.nodes[kp_id].name
        return f"未知知识点{kp_id}"

    def get_kp_by_chapter(self, chapter: str) -> List[int]:
        """按章节获取知识点"""
        return [kp_id for kp_id, kp in self.nodes.items() if kp.chapter == chapter]

    def get_all_chapters(self) -> List[str]:
        """获取所有章节"""
        chapters = []
        for kp in self.nodes.values():
            if kp.chapter not in chapters:
                chapters.append(kp.chapter)
        return chapters

    def to_dict(self) -> dict:
        """序列化为字典（供前端使用）"""
        nodes = []
        for kp_id, kp in self.nodes.items():
            nodes.append({
                "id": kp.id,
                "name": kp.name,
                "chapter": kp.chapter,
                "difficulty": kp.difficulty,
                "prerequisites": kp.prerequisites,
            })
        # 边
        edges = []
        for kp_id, kp in self.nodes.items():
            for prereq_id in kp.prerequisites:
                edges.append({"source": prereq_id, "target": kp_id, "relation": "前置"})
        return {"nodes": nodes, "edges": edges}

    def save_to_file(self, filepath: str):
        """保存知识图谱到JSON文件"""
        data = self.to_dict()
        with open(filepath, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    def load_from_file(self, filepath: str) -> bool:
        """从JSON文件恢复知识图谱（动态编辑的持久化）。成功返回 True"""
        try:
            with open(filepath, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if not data.get("nodes"):
                return False
            candidate = KnowledgeGraph()
            for n in data['nodes']:
                node_id = n['id']
                difficulty = float(n.get('difficulty', 0.3))
                if isinstance(node_id, bool) or not isinstance(node_id, int) or node_id < 1 or node_id in candidate.nodes:
                    raise ValueError('知识点ID必须是唯一正整数')
                if not np.isfinite(difficulty) or not 0 <= difficulty <= 1:
                    raise ValueError('知识点难度必须位于0~1')
                prerequisites = list(n.get('prerequisites', []))
                if len(set(prerequisites)) != len(prerequisites):
                    raise ValueError('前置关系重复')
                candidate.add_node(KnowledgePoint(node_id, str(n['name']), str(n['chapter']), difficulty, prerequisites))
            for node in candidate.nodes.values():
                if any(pre not in candidate.nodes or pre == node.id for pre in node.prerequisites):
                    raise ValueError('前置关系引用未知节点或自身')
            if candidate.topological_sort(candidate.get_all_kp_ids()) is None:
                raise ValueError('知识图谱包含环路')
            candidate._build_adjacency_matrix()
            self.nodes, self.max_id, self.adjacency_matrix = candidate.nodes, candidate.max_id, candidate.adjacency_matrix
            return True
        except Exception as e:
            print(f"[知识图谱] 加载 {filepath} 失败: {e}")
            return False

    def print_stats(self):
        """打印知识图谱统计信息"""
        print(f"知识点总数: {len(self.nodes)}")
        print(f"章节总数: {len(self.get_all_chapters())}")
        for chapter in self.get_all_chapters():
            kps = self.get_kp_by_chapter(chapter)
            print(f"  {chapter}: {len(kps)}个知识点")
        print(f"前置关系总数: {sum(len(kp.prerequisites) for kp in self.nodes.values())}")


if __name__ == "__main__":
    kg = KnowledgeGraph()
    kg.build_graph()
    kg.print_stats()

    # 测试：获取与"指针与数组"(id=44)关联的知识点
    print("\n与'指针与数组'关联的知识点:")
    related = kg.get_related_knowledge_points(44, top_k=5)
    for kp_id, weight in related:
        print(f"  {kg.get_kp_name(kp_id)} (关联度: {weight:.3f})")
