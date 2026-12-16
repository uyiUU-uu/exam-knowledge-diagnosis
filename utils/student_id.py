"""
学号兼容层：统一归一化学号格式，供所有路由复用。
避免在 server.py 与各 router 模块间循环引用。
"""

import re
from typing import Optional
from fastapi import HTTPException, Path, Depends


# 正则：支持 1 / S001 / s001 / stu-001 / STU_001 等写法
_STUDENT_ID_RE = re.compile(r'^[A-Za-z]*[-_]?(\d+)$')

# 全局默认 DataProcessor，可由测试或应用设置
_default_data_processor = None

def set_default_data_processor(dp):
    """设置默认 DataProcessor，供 resolve_raw_student_id 使用"""
    global _default_data_processor
    _default_data_processor = dp

def get_default_data_processor():
    return _default_data_processor


def parse_student_id(raw) -> int:
    """把任意学号写法归一化成整数。无法识别时抛 422。"""
    s = str(raw).strip()
    m = _STUDENT_ID_RE.match(s)
    if not m:
        raise HTTPException(
            status_code=422,
            detail=f"无法识别的学号：{raw}（支持 1 / S001 / s001 这类写法）"
        )
    return int(m.group(1))


def resolve_sid(student_id: str = Path(..., description="学号，支持 1 / S001 / s001")) -> int:
    """FastAPI 依赖：把路径参数里的学号统一解析为整数。"""
    return parse_student_id(student_id)


def resolve_raw_student_id(raw_sid, data_processor=None) -> Optional[str]:
    """
    把批改侧学号（S001 / 1）映射到认知诊断侧的「原始键」。

    注意：DataProcessor 从 CSV 加载时用 str(row[student_id]) 作键（如 "1" 和 "120"），
    因此这里必须返回字符串形式；若直接传 int 会被当成新学生插入，
    导致学生总数超出模型嵌入维度、批量推理越界。
    找不到对应学生返回 None（调用方跳过并计数，避免产生幽灵学生）。
    """
    if data_processor is None:
        # 尝试从 api.server 获取 data_processor
        try:
            import api.server as server_module
            data_processor = getattr(server_module, 'data_processor', None)
        except ImportError:
            pass
        if data_processor is None:
            data_processor = get_default_data_processor()
    if data_processor is None:
        return None
    keys = data_processor.student_map.keys()
    candidates = [str(raw_sid).strip()]
    try:
        candidates.append(str(parse_student_id(raw_sid)))
    except HTTPException:
        pass
    for c in candidates:
        if c in keys:
            return c
    try:
        normalized = parse_student_id(raw_sid)
    except HTTPException:
        return None
    matches = []
    for key in keys:
        try:
            if parse_student_id(key) == normalized:
                matches.append(key)
        except HTTPException:
            continue
    return matches[0] if len(matches) == 1 else None
