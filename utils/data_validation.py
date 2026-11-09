"""
上传数据校验工具
================================
校验上传的 Excel/CSV 成绩单，兼容多种列名与知识点ID格式。
"""

import ast
import re
from typing import List, Tuple

import pandas as pd

try:
    import numpy as np
    NUMERIC_TYPES = (int, float, np.integer, np.floating)
except ImportError:
    NUMERIC_TYPES = (int, float)


def parse_kp_ids(value: object) -> List[int]:
    """
    解析知识点ID字段，兼容多种格式：
    - "1,2,3"
    - "[1, 2, 3]"（CSV 中 JSON 数组字符串）
    - 整数 5
    - ["1", "2"]（Excel 数组）
    解析失败返回空列表。
    """
    if value is None:
        return []
    # 数值类型
    if isinstance(value, NUMERIC_TYPES):
        v = int(value)
        return [v] if v > 0 else []
    # 列表类型（Excel 单元格数组）
    if isinstance(value, (list, tuple)):
        result = []
        for x in value:
            try:
                xv = int(float(str(x).strip()))
                if xv > 0:
                    result.append(xv)
            except (ValueError, TypeError):
                continue
        return result
    # 字符串类型
    s = str(value).strip()
    if not s:
        return []
    # 尝试 JSON 数组 "[1, 2, 3]"
    if s.startswith('[') and s.endswith(']'):
        try:
            parsed = ast.literal_eval(s)
            if isinstance(parsed, list):
                return [int(x) for x in parsed if str(x).strip().lstrip('-').isdigit()]
        except (ValueError, SyntaxError):
            pass
    # 逗号/空格分隔 "1,2 3"
    parts = re.split(r'[,，;\s]+', s)
    result = []
    for p in parts:
        p = p.strip()
        if p.lstrip('-').isdigit():
            v = int(p)
            if v > 0:
                result.append(v)
    return result


def validate_upload_df(df: pd.DataFrame, kp_range: Tuple[int, int],
                       max_kp_per_question: int = 8) -> Tuple[List[str], List[str]]:
    """
    校验上传的成绩单 DataFrame，返回 (错误列表, 警告列表)。

    参数:
        df: 上传解析后的 DataFrame
        kp_range: (min_kp, max_kp) 知识点ID合法范围
        max_kp_per_question: 单题最大知识点数

    返回:
        (errors, warnings)：errors 非空时不应继续导入
    """
    errors, warnings = [], []
    if df.empty:
        errors.append("文件为空，未读取到任何行")
        return errors, warnings

    # 1. 学号列
    sid_col = _pick_column(df, ['学号', 'student_id', '学生'])
    if sid_col is None:
        errors.append("缺少学号列（支持列名：学号/student_id/学生）")
    elif df[sid_col].isna().any() or (df[sid_col].astype(str).str.strip() == '').any():
        errors.append("学号列存在空值")

    # 2. 题号列
    qid_col = _pick_column(df, ['题号', 'question_id', '题目'])
    if qid_col is None:
        errors.append("缺少题号列（支持列名：题号/question_id/题目），请为每道题提供稳定题号")
    elif df[qid_col].isna().any() or (df[qid_col].astype(str).str.strip() == '').any():
        errors.append("题号列存在空值")

    # 3. 对错列
    correct_col = _pick_column(df, ['对错', 'correct', '结果', '是否答对'])
    if correct_col is None:
        errors.append("缺少对错列（支持列名：对错/correct/结果）")
    else:
        bad = df[correct_col].dropna()
        if not bad.isin([0, 1, '0', '1', True, False]).all():
            errors.append("对错列只能包含 0/1")

    # 4. 知识点列
    kp_col = _pick_column(df, ['知识点', 'kp_ids', '知识点了'])
    if kp_col is None:
        errors.append("缺少知识点列（支持列名：知识点/kp_ids）")
    else:
        min_kp, max_kp = kp_range
        for idx, val in df[kp_col].items():
            ids = parse_kp_ids(val)
            if not ids:
                warnings.append(f"第 {idx + 2} 行知识点无法解析: {val!r}")
                continue
            if len(ids) > max_kp_per_question:
                warnings.append(f"第 {idx + 2} 行知识点数量 {len(ids)} 超过上限 {max_kp_per_question}")
            out_of_range = [k for k in ids if k < min_kp or k > max_kp]
            if out_of_range:
                errors.append(f"第 {idx + 2} 行知识点ID {out_of_range} 超出范围 [{min_kp}, {max_kp}]")

    return errors, warnings


def _pick_column(df: pd.DataFrame, candidates: List[str]) -> str:
    """从候选列名中匹配实际存在的列（不区分大小写）"""
    lower_map = {str(c).strip().lower(): c for c in df.columns}
    for cand in candidates:
        if cand.lower() in lower_map:
            return lower_map[cand.lower()]
    return None
