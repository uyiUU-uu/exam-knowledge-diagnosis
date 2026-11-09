"""
成绩单 CSV 模板生成工具
================================
生成带表头与示例行的上传模板，供用户参考格式。
"""

import csv
import os
from typing import Optional


TEMPLATE_HEADER = ['学号', '题号', '知识点', '对错']
TEMPLATE_ROWS = [
    ['2024001', 'Q1', '1,2,3', '1'],
    ['2024001', 'Q2', '12', '0'],
    ['2024002', 'Q3', '42,43', '1'],
    ['2024002', 'Q4', '50,51', '0'],
    ['2024003', 'Q5', '5,6', '1'],
]


def generate_template_csv(path: str, rows: Optional[list] = None) -> str:
    """
    生成上传模板 CSV。

    参数:
        path: 保存路径
        rows: 示例数据行（可选，默认 5 行）

    返回:
        实际保存的路径
    """
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        writer.writerow(TEMPLATE_HEADER)
        writer.writerows(rows if rows is not None else TEMPLATE_ROWS)
    return path


if __name__ == '__main__':
    out = generate_template_csv(
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     'data', 'upload_template.csv'))
    print(f"模板已生成: {out}")
