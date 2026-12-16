"""数据处理单元测试"""

import numpy as np
import pytest

from data.data_processor import DataProcessor


def test_add_record_builds_mapping():
    dp = DataProcessor(num_kp=65)
    dp.add_record("STU_A", "Q_A", [1, 2], 1)
    dp.add_record("STU_A", "Q_B", [3], 0)
    assert len(dp.records) == 2
    assert "STU_A" in dp.student_map
    assert "Q_A" in dp.question_map
    assert "Q_B" in dp.question_map
    # 同一学生内部编号一致
    assert dp.records[0].student_id == dp.records[1].student_id


def test_load_from_csv_record_count(dp):
    # 脱敏演示数据集：120 名学生 × 80 道题，每人作答整份试卷
    assert len(dp.records) == 9600


def test_student_and_question_maps(dp):
    assert len(dp.student_map) == 120
    # 题号去重后的题目数
    assert len(dp.question_map) == 80


def test_build_training_data_shape(dp):
    student_ids, kp_ids, kp_masks, labels, max_kp = dp.build_training_data()
    n = len(dp.records)
    assert student_ids.shape == (n,)
    assert kp_ids.shape == (n, max_kp)
    assert kp_masks.shape == (n, max_kp)
    assert labels.shape == (n,)
    # mask 为 0/1
    assert set(np.unique(kp_masks)).issubset({0.0, 1.0})
    # 标签为 0/1
    assert set(np.unique(labels)).issubset({0.0, 1.0})


def test_kp_ids_within_range(dp):
    student_ids, kp_ids, kp_masks, labels, max_kp = dp.build_training_data()
    # 有效知识点（mask=1 的位置）ID 在 [1, 65]
    valid = kp_ids[kp_masks == 1]
    assert valid.min() >= 1
    assert valid.max() <= 65


def test_train_test_split_ratio(dp):
    train, test, max_kp = dp.train_test_split(test_ratio=0.2)
    n = len(dp.records)
    assert len(train[0]) + len(test[0]) == n
    # 比例约 8:2（允许取整误差）
    assert 0.75 < len(train[0]) / n < 0.85


def test_train_test_split_no_leakage(dp):
    """划分非按学生分组：绝大多数学生的记录应同时出现在训练集与测试集。
    若按学生分组划分，交集比例会很低，评估会失真。"""
    train, test, _ = dp.train_test_split(test_ratio=0.2)
    train_sids = set(train[0].tolist())
    test_sids = set(test[0].tolist())
    overlap_ratio = len(train_sids & test_sids) / max(len(train_sids), 1)
    # 至少 95% 的学生其记录被随机拆分到两侧（而非整生划入一侧）
    assert overlap_ratio > 0.95
