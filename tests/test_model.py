"""认知诊断模型单元测试"""

import torch

from model.diagnosis_model import CognitiveDiagnosisModel


def build_small_model(kg, use_attention=True):
    return CognitiveDiagnosisModel(
        num_students=10,
        num_kp=len(kg.nodes),
        embed_dim=64,
        adjacency_matrix=kg.adjacency_matrix,
        dropout=0.35,
        use_knowledge_attention=use_attention,
    )


def test_forward_output_shape(kg):
    model = build_small_model(kg)
    model.eval()
    student_ids = torch.LongTensor([1, 2])
    kp_ids = torch.LongTensor([[1, 2, 3], [4, 5, 6]])
    kp_masks = torch.ones(2, 3)
    with torch.no_grad():
        out = model(student_ids, kp_ids, kp_masks)
    assert out.shape == (2, 3)


def test_mastery_in_range(kg):
    model = build_small_model(kg)
    model.eval()
    with torch.no_grad():
        mastery = model.get_student_mastery(1, [1, 2, 3, 4, 5])
    assert mastery.shape == (5,)
    assert float(mastery.min()) >= 0.0
    assert float(mastery.max()) <= 1.0


def test_save_load_weight_roundtrip(kg, tmp_path):
    """保存/加载权重后，同一输入预测结果应完全一致"""
    model = build_small_model(kg)
    model.eval()
    student_ids = torch.LongTensor([1])
    kp_ids = torch.LongTensor([[1, 2]])
    kp_masks = torch.ones(1, 2)

    with torch.no_grad():
        before = model(student_ids, kp_ids, kp_masks).clone()

    path = tmp_path / "test_model.pth"
    torch.save(model.state_dict(), path)

    loaded = build_small_model(kg)
    loaded.load_state_dict(torch.load(path, map_location='cpu'))
    loaded.eval()
    with torch.no_grad():
        after = loaded(student_ids, kp_ids, kp_masks)

    assert torch.allclose(before, after, atol=1e-6)


def test_ablation_without_attention(kg):
    """消融路径（关闭知识图谱注意力）应可正常前向"""
    model = build_small_model(kg, use_attention=False)
    model.eval()
    student_ids = torch.LongTensor([1, 2])
    kp_ids = torch.LongTensor([[1, 2], [3, 4]])
    kp_masks = torch.ones(2, 2)
    with torch.no_grad():
        out = model(student_ids, kp_ids, kp_masks)
    assert out.shape == (2, 2)
    assert torch.isfinite(out).all()
