"""针对已修复缺陷的回归测试（防止退化）

覆盖三类曾经真实发生过的故障：
1. 训练权重维度不匹配 / 文件损坏导致后端启动崩溃（多为上传异构数据后触发）
2. 学生编号拼接文件名导致的路径遍历
3. HTML 转义不彻底
"""

import numpy as np
import pytest
import torch

from api.server import _esc_html, _safe_filename, load_state_dict_compat
from model.diagnosis_model import CognitiveDiagnosisModel


def _make_model(num_students: int, num_kp: int = 10) -> CognitiveDiagnosisModel:
    adj = np.eye(num_kp + 1, dtype=np.float32)
    return CognitiveDiagnosisModel(num_students=num_students, num_kp=num_kp,
                                   embed_dim=8, adjacency_matrix=adj, dropout=0.0)


def test_incompatible_weights_are_skipped_not_crash(tmp_path):
    """权重人数与数据不一致时必须跳过加载并返回 False，绝不能抛出 RuntimeError"""
    path = str(tmp_path / "bad.pth")
    torch.save(_make_model(5).state_dict(), path)

    model = _make_model(20)
    assert load_state_dict_compat(model, path, 20, "cpu") is False
    # 模型仍可正常前向（使用初始化权重），服务不会因此不可用
    out = model.get_student_mastery(1, list(range(1, 11)))
    assert out.shape == (10,)


def test_corrupted_weights_file_does_not_crash(tmp_path):
    path = str(tmp_path / "corrupt.pth")
    with open(path, "wb") as f:
        f.write(b"\x00\x01not-a-checkpoint\xff\xfe")

    model = _make_model(20)
    assert load_state_dict_compat(model, path, 20, "cpu") is False


def test_meta_format_weights_load_successfully(tmp_path):
    """训练归档格式 {state_dict, num_students, ...} 应能正常加载"""
    path = str(tmp_path / "meta.pth")
    torch.save({"state_dict": _make_model(20).state_dict(),
                "num_students": 20, "num_kp": 10}, path)

    model = _make_model(20)
    assert load_state_dict_compat(model, path, 20, "cpu") is True


def test_missing_file_returns_false(tmp_path):
    model = _make_model(20)
    assert load_state_dict_compat(model, str(tmp_path / "nope.pth"), 20, "cpu") is False


@pytest.mark.parametrize("raw", ["../../evil", "..\\..\\windows\\x", "S<001>", "a/b/c"])
def test_safe_filename_blocks_traversal(raw):
    name = _safe_filename(raw)
    assert ".." not in name and "/" not in name and "\\" not in name


def test_esc_html_escapes_quotes():
    out = _esc_html('<img src=x onerror="alert(1)">')
    assert "<" not in out and ">" not in out and '"' not in out
