"""
认知诊断模型
================================
基于知识点关联与注意力机制的认知诊断模型

核心思路：
1. 每个知识点有一个嵌入向量（表示知识点特征）
2. 每个学生有一个能力向量（表示学生能力）
3. 知识点关联矩阵提供知识点间的关系信息
4. 注意力机制：在做诊断时，关联知识点之间互相影响
5. 输出：学生对每个知识点的掌握概率（0~1）

参考：基于知识点关系增强的静态认知诊断模型的思想
- 用知识点关联矩阵增强诊断效果
- 用注意力机制建模知识点间的影响权重
"""

import torch
import torch.nn as nn
import torch.nn.functional as F
import numpy as np
from typing import Optional, Dict, List


class KnowledgeAwareAttention(nn.Module):
    """知识点关联增强的注意力机制（GAT式邻居级注意力 + 学生条件门控）

    相比旧版（固定图谱权重加权和）的三点改进：
    1. 邻居级注意力：对每个关联知识点学习注意力权重（而非使用固定图谱值）
    2. 去掉自环：邻居聚合只包含"真正的关联知识点"，门控语义清晰
    3. 门控引入学生能力："该信自己还是邻居"随学生变化，实现个性化诊断
    """

    def __init__(self, embed_dim: int, num_kp: int, adjacency_matrix: np.ndarray,
                 dropout: float = 0.0):
        super().__init__()
        self.embed_dim = embed_dim
        self.num_kp = num_kp

        # 知识点嵌入：每个知识点学习一个向量表示
        self.kp_embedding = nn.Embedding(num_kp + 1, embed_dim, padding_idx=0)
        self.kp_dropout = nn.Dropout(dropout)

        # 邻接矩阵：去掉自环并按行归一化，仅作为"邻居mask + 先验权重"
        adj = torch.FloatTensor(adjacency_matrix).clone()
        adj.fill_diagonal_(0.0)  # 去掉自环，邻居必须是"真正的关联知识点"
        row_sum = adj.sum(dim=1, keepdim=True).clamp(min=1e-8)
        adj = adj / row_sum
        self.register_buffer('adjacency', adj)

        # 邻居级注意力：alpha_ij = LeakyReLU(wa([h_i || h_j]))
        self.attn_wa = nn.Linear(embed_dim * 2, 1)
        self.leaky_relu = nn.LeakyReLU(0.2)

        # 学生条件门控：gate = sigmoid(wg([h_i || neighbor_sum || s]))
        self.gate_w = nn.Linear(embed_dim * 3, 1)
        # 残差连接
        self.residual = nn.Linear(embed_dim, embed_dim)
        # LayerNorm
        self.ln = nn.LayerNorm(embed_dim)

    def forward(self, kp_ids: torch.Tensor,
                student_emb: Optional[torch.Tensor] = None) -> torch.Tensor:
        """
        输入知识点ID和学生能力向量，返回关联增强+注意力后的知识点嵌入
        kp_ids:       [B, K] 知识点ID
        student_emb:  [B, D] 学生能力向量（可选；None 时门控退化为只由知识点决定）
        返回:         [B, K, D] 增强后的知识点嵌入
        """
        B, K = kp_ids.shape

        # 1. 当前知识点嵌入 [B, K, D]（加 dropout 缓解过拟合）
        kp_emb = self.kp_dropout(self.kp_embedding(kp_ids))

        # 2. 全部知识点嵌入 [N+1, D]
        all_ids = torch.arange(0, self.num_kp + 1, device=kp_ids.device)
        all_emb = self.kp_embedding(all_ids)

        # 3. 邻居 mask + 先验权重 [B, K, N+1]（已去自环、行归一化）
        neighbor_prior = self.adjacency[kp_ids]

        # 4. 邻居级注意力分数 alpha_ij（对所有节点 j 打分）
        #    h_i: [B, K, 1, D], h_j: [1, 1, N+1, D] -> pair: [B, K, N+1, 2D]
        # Split the linear projection to avoid materializing [B,K,N,2D].
        left = F.linear(kp_emb, self.attn_wa.weight[:, :self.embed_dim], self.attn_wa.bias)
        right = F.linear(all_emb, self.attn_wa.weight[:, self.embed_dim:]).view(1, 1, -1)
        alpha_logits = self.leaky_relu(left + right)  # [B, K, N+1]

        # 5. 先验加权 + 屏蔽非邻居（softmax 前将非邻居置 -inf）
        attn_logits = alpha_logits + torch.log(neighbor_prior + 1e-8)
        attn_logits = torch.where(neighbor_prior > 0, attn_logits,
                                  torch.full_like(attn_logits, -1e9))
        attn_w = torch.softmax(attn_logits, dim=-1)             # [B, K, N+1]
        # An isolated concept has no neighbors, not a uniform mixture of all concepts.
        attn_w = attn_w * (neighbor_prior > 0)
        attn_w = attn_w / attn_w.sum(dim=-1, keepdim=True).clamp(min=1e-8)
        # DropEdge：对注意力权重做 dropout 后重新归一化（训练时随机丢弃邻居边）
        if self.training and self.kp_dropout.p > 0:
            attn_w = self.kp_dropout(attn_w)
            attn_w = attn_w / attn_w.sum(dim=-1, keepdim=True).clamp(min=1e-8)

        # 6. 邻居聚合（纯关联知识点，不含自环） [B, K, D]
        neighbor_sum = torch.einsum('bkj,jd->bkd', attn_w, all_emb)

        # 7. 学生条件门控
        if student_emb is None:
            student_emb = torch.zeros(B, self.embed_dim, device=kp_ids.device)
        s = student_emb.unsqueeze(1).expand(-1, K, -1)          # [B, K, D]
        gate_in = torch.cat([kp_emb, neighbor_sum, s], dim=-1)  # [B, K, 3D]
        gate = torch.sigmoid(self.gate_w(gate_in))              # [B, K, 1]

        # 8. 加权融合 + 残差连接 + LayerNorm
        enhanced = gate * neighbor_sum + (1 - gate) * kp_emb
        enhanced = enhanced + self.residual(kp_emb)
        enhanced = self.ln(enhanced)

        return enhanced  # [B, K, D]


class CognitiveDiagnosisModel(nn.Module):
    """
    认知诊断模型

    输入：
    - 学生ID
    - 知识点ID列表（每道题对应的知识点）
    - 答题结果（对/错）

    输出：
    - 学生对每个知识点的掌握概率（0~1）
    """

    def __init__(self,
                 num_students: int,
                 num_kp: int,
                 embed_dim: int = 64,
                 adjacency_matrix: Optional[np.ndarray] = None,
                 dropout: float = 0.2,
                 use_knowledge_attention: bool = True,
                 num_questions: int = 0,
                 question_aggregation: str = "geometric"):
        super().__init__()

        self.num_kp = num_kp
        self.embed_dim = embed_dim
        self.use_knowledge_attention = use_knowledge_attention
        self.num_questions = num_questions
        if question_aggregation not in {"mean", "geometric"}:
            raise ValueError("Unsupported question aggregation")
        self.question_aggregation = question_aggregation
        self.question_difficulty = nn.Embedding(num_questions + 1, 1, padding_idx=0) if num_questions else None
        if self.question_difficulty is not None:
            nn.init.zeros_(self.question_difficulty.weight)

        # 学生能力嵌入 [num_students+1, embed_dim]
        self.student_embedding = nn.Embedding(num_students + 1, embed_dim, padding_idx=0)

        # 知识点关联注意力模块
        if adjacency_matrix is None:
            # 默认单位矩阵
            adjacency_matrix = np.eye(num_kp + 1, dtype=np.float32)

        self.kp_attention = KnowledgeAwareAttention(embed_dim, num_kp, adjacency_matrix,
                                                    dropout=dropout)

        # 知识点难度嵌入
        self.kp_difficulty = nn.Embedding(num_kp + 1, 1, padding_idx=0)

        # 诊断预测层
        self.diagnosis_layer = nn.Sequential(
            nn.Linear(embed_dim * 2, embed_dim),
            nn.ReLU(),
            nn.Dropout(dropout),
            nn.Linear(embed_dim, 1),
            nn.Sigmoid()
        )

        self.dropout = nn.Dropout(dropout)

    def forward(self,
                student_ids: torch.Tensor,
                kp_ids: torch.Tensor,
                kp_mask: Optional[torch.Tensor] = None) -> torch.Tensor:
        """
        预测学生对知识点的掌握概率

        参数:
            student_ids: [batch_size] 学生ID
            kp_ids: [batch_size, num_kp] 知识点ID列表
            kp_mask: [batch_size, num_kp] 知识点mask（1=有效，0=padding）

        返回:
            mastery: [batch_size, num_kp] 掌握概率 0~1
        """
        # 1. 学生能力向量 [B, D]（加 dropout 缓解过拟合）
        student_emb = self.dropout(self.student_embedding(student_ids))  # [B, D]

        # 2. 知识点嵌入（可开关的关联注意力增强）
        if self.use_knowledge_attention:
            # 关联增强嵌入 [B, K, D]：邻居级注意力 + 学生条件门控
            kp_emb = self.kp_attention(kp_ids, student_emb)
        else:
            # 消融模式：跳过关联增强，直接用知识点嵌入
            kp_emb = self.kp_attention.kp_embedding(kp_ids)

        # 3. 学生能力广播到每个知识点 [B, K, D]
        student_emb_expanded = student_emb.unsqueeze(1).expand(-1, kp_ids.size(1), -1)

        # 4. 拼接学生能力和知识点嵌入 [B, K, 2D]
        combined = torch.cat([student_emb_expanded, kp_emb], dim=-1)

        # 5. 预测掌握概率 [B, K, 1] -> [B, K]
        mastery = self.diagnosis_layer(combined).squeeze(-1)

        # 6. mask处理
        if kp_mask is not None:
            mastery = mastery * kp_mask

        return mastery  # [B, K] 每个知识点掌握概率 0~1

    def predict_question(self, student_ids, kp_ids, kp_mask, question_ids=None):
        """Predict an answer separately from the neutral-item mastery estimate."""
        mastery = self.forward(student_ids, kp_ids, kp_mask)
        denom = kp_mask.sum(dim=1).clamp(min=1)
        if self.question_aggregation == "geometric":
            base = torch.exp((torch.log(mastery.clamp(min=1e-6)) * kp_mask).sum(dim=1) / denom)
        else:
            base = (mastery * kp_mask).sum(dim=1) / denom
        if self.question_difficulty is not None and question_ids is not None:
            difficulty = self.question_difficulty(question_ids).squeeze(-1)
            return torch.sigmoid(torch.logit(base.clamp(1e-6, 1 - 1e-6)) - difficulty)
        return base

    def get_student_mastery(self, student_id: int, all_kp_ids: List[int],
                            device: str = 'cpu') -> np.ndarray:
        """获取指定学生对所有知识点的掌握度"""
        self.eval()
        with torch.no_grad():
            student_tensor = torch.LongTensor([student_id]).to(device)
            kp_tensor = torch.LongTensor([all_kp_ids]).to(device)
            mastery = self.forward(student_tensor, kp_tensor)
            return mastery.cpu().numpy()[0]

    def get_student_mastery_uncertainty(self, student_id: int, all_kp_ids: List[int],
                                        device: str = 'cpu', n_samples: int = 30):
        """dropout 蒙特卡洛：返回掌握度均值 + 标准差（不确定度量）

        原理：推理时开启 dropout（self.train()），同一输入前向传播 N 次，
        每次 dropout 随机丢弃不同单元，得到 N 个掌握度样本。样本标准差
        反映"模型对这个掌握度有多大把握"——数据越少、越不确定，std 越大。

        95% 置信区间约 = mean ± 1.96 * std。

        返回: (mean: np.ndarray[num_kp], std: np.ndarray[num_kp])
        """
        was_training = self.training
        self.train()  # 开启 dropout 做 MC 采样（本模型无 BatchNorm，train 只影响 dropout）
        samples = []
        with torch.no_grad():
            student_tensor = torch.LongTensor([student_id]).to(device)
            kp_tensor = torch.LongTensor([all_kp_ids]).to(device)
            for _ in range(n_samples):
                mastery = self.forward(student_tensor, kp_tensor)
                samples.append(mastery.cpu().numpy()[0])
        samples = np.array(samples)  # [n_samples, num_kp]
        mean = samples.mean(axis=0)
        std = samples.std(axis=0)
        self.train(was_training)  # 恢复原 eval/train 状态
        return mean, std

    def get_class_mastery(self, student_ids: List[int], all_kp_ids: List[int],
                          device: str = 'cpu') -> Dict[int, np.ndarray]:
        """获取多个学生的知识掌握度"""
        results = {}
        for sid in student_ids:
            results[sid] = self.get_student_mastery(sid, all_kp_ids, device)
        return results


if __name__ == "__main__":
    # 快速测试
    import sys
    sys.path.append('..')
    from knowledge_graph.kg_builder import KnowledgeGraph

    # 构建知识图谱
    kg = KnowledgeGraph()
    kg.build_graph()
    print(f"知识点数量: {len(kg.nodes)}")

    # 初始化模型
    num_kp = len(kg.nodes)
    num_students = 100
    model = CognitiveDiagnosisModel(
        num_students=num_students,
        num_kp=num_kp,
        embed_dim=64,
        adjacency_matrix=kg.adjacency_matrix,
    )

    # 模拟预测
    all_kp_ids = kg.get_all_kp_ids()
    student_id = 5

    mastery = model.get_student_mastery(student_id, all_kp_ids)
    print(f"\n学生{student_id}的知识掌握度:")
    for i, kp_id in enumerate(all_kp_ids[:10]):
        print(f"  {kg.get_kp_name(kp_id)}: {mastery[i]:.4f}")

    total_params = sum(p.numel() for p in model.parameters())
    print(f"\n模型总参数量: {total_params:,}")
