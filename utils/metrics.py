"""
指标计算工具
================================
AUC / Accuracy / RMSE 等评估指标的统一实现，
供 trainer 与上传训练进度回调复用。
"""

import numpy as np
from typing import List, Union


def compute_auc(preds: Union[List[float], np.ndarray],
                labels: Union[List[float], np.ndarray]) -> float:
    """计算 AUC（二分类，简化实现）"""
    preds = np.array(preds)
    labels = np.array(labels)
    pos = preds[labels == 1]
    neg = preds[labels == 0]
    if len(pos) == 0 or len(neg) == 0:
        return 0.5
    # Sorted negative scores give exact half credit to ties in O(n log n).
    neg = np.sort(neg)
    lower = np.searchsorted(neg, pos, side='left')
    upper = np.searchsorted(neg, pos, side='right')
    return float(np.sum(lower + 0.5 * (upper - lower)) / (len(pos) * len(neg)))



def compute_accuracy(preds: Union[List[float], np.ndarray],
                     labels: Union[List[float], np.ndarray]) -> float:
    """计算准确率（阈值 0.5）"""
    preds = np.array(preds)
    labels = np.array(labels)
    binary_preds = (preds > 0.5).astype(int)
    return float(np.mean(binary_preds == labels))


def compute_rmse(preds: Union[List[float], np.ndarray],
                 labels: Union[List[float], np.ndarray]) -> float:
    """计算均方根误差 RMSE"""
    preds = np.array(preds)
    labels = np.array(labels)
    return float(np.sqrt(np.mean((preds - labels) ** 2)))
