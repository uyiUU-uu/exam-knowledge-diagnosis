"""API 身份和数据归属校验；无令牌的本地演示仍可显式关闭认证。"""
import os

from fastapi import HTTPException, Request
from utils.auth import verify_token


def same_student_id(left, right):
    """学生账号和历史答卷兼容 S001 / 1；不用于教师账号身份。"""
    from utils.student_id import parse_student_id
    try:
        return parse_student_id(left) == parse_student_id(right)
    except HTTPException:
        return str(left) == str(right)


def require_authenticated(request: Request, allow_demo: bool = True):
    authorization = request.headers.get("Authorization", "").strip()
    if not authorization:
        # 演示账号有管理权限。仅显式关闭认证时开放，缺失、空值或拼写错误均要求登录。
        if allow_demo and os.environ.get("AUTH_REQUIRED", "").strip().lower() == "false":
            return {"role": "demo"}
        raise HTTPException(401, "需要登录")
    if not authorization.startswith("Bearer "):
        raise HTTPException(401, "登录令牌格式无效")
    secret = os.environ.get("AUTH_TOKEN_SECRET", "")
    if not secret or secret.startswith("CHANGE_ME"):
        raise HTTPException(503, "未配置 AUTH_TOKEN_SECRET")
    try:
        claims = verify_token(authorization.removeprefix("Bearer ").strip(), secret)
        if not claims.get("sub"):
            raise ValueError("缺少账号身份")
    except Exception:
        raise HTTPException(401, "未登录或令牌无效")
    if claims.get("role") == "student":
        from api.routers.auth import student_is_approved
        if not student_is_approved(str(claims["sub"])):
            raise HTTPException(403, "账号正在等待教师审核")
    return claims


def require_teacher(request: Request):
    claims = require_authenticated(request)
    if claims.get("role") not in {"teacher", "admin", "demo"}:
        raise HTTPException(403, "需要教师或管理员权限")
    return claims


def require_admin(request: Request):
    claims = require_teacher(request)
    if claims.get("role") not in {"admin", "demo"}:
        raise HTTPException(403, "需要管理员权限")
    return claims


def owns_active_dataset(request: Request, teacher_id) -> bool:
    """当前诊断版本是否由该教师导入并发布；名单归属以此为准。"""
    metadata = getattr(request.app.state, 'model_metadata', None) or {}
    owner = metadata.get('teacher_id')
    return bool(owner) and str(owner) == str(teacher_id)


def teacher_owns_active_dataset(request: Request, teacher_id, student_id) -> bool:
    """数据集归属教师可查看名单内的全部学生，不要求学生先注册。"""
    if not owns_active_dataset(request, teacher_id):
        return False
    from utils.student_id import resolve_raw_student_id
    proc = getattr(request.app.state, 'data_processor', None)
    return proc is not None and resolve_raw_student_id(student_id, proc) is not None


def require_student_or_teacher(request: Request, student_id):
    claims = require_authenticated(request)
    role = claims.get("role")
    if role in {"admin", "demo"}:
        return claims
    if role == "student" and same_student_id(claims.get("sub"), student_id):
        return claims
    if role == "teacher":
        from api.routers.auth import teacher_can_access_student
        if teacher_can_access_student(str(claims["sub"]), str(student_id)):
            return claims
        if teacher_owns_active_dataset(request, claims.get("sub"), student_id):
            return claims
    raise HTTPException(403, "只能访问本人或所属班级的学习数据")
