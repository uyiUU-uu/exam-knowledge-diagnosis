"""账号、班级与邀请码（试点阶段身份资料保存于 data/users.json）。"""
import json
import os
import secrets
import threading
from functools import wraps

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from utils.auth import issue_token, verify_token
from utils.passwords import hash_password, verify_password
from utils.student_id import resolve_raw_student_id

router = APIRouter(prefix="/api/auth", tags=["Authentication"])
PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "data", "users.json")
_ACCOUNT_LOCK = threading.RLock()


def _account_transaction(function):
    """在路由线程池中保护完整的「读取—修改—替换」账号操作。"""
    @wraps(function)
    def locked(*args, **kwargs):
        with _ACCOUNT_LOCK:
            return function(*args, **kwargs)
    return locked

class Credentials(BaseModel):
    user_id: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=6, max_length=200)
    role: str = "student"
    invite_code: str = ""

class ClassCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)

@_account_transaction
def _load():
    try:
        with open(PATH, encoding="utf-8") as source:
            data = json.load(source)
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError) as exc:
        raise HTTPException(503, "账号文件读取失败，请检查备份及文件权限") from exc
    if not isinstance(data, dict) or any(not isinstance(data.get(key, {}), dict)
                                         for key in ("users", "classes")):
        raise HTTPException(503, "账号文件格式异常，请联系管理员")
    data.setdefault("users", {})
    data.setdefault("classes", {})
    return data

@_account_transaction
def _save(data):
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    temporary = PATH + ".tmp"
    with open(temporary, "w", encoding="utf-8") as target:
        json.dump(data, target, ensure_ascii=False)
    os.replace(temporary, PATH)

def _secret():
    return os.environ.get("AUTH_TOKEN_SECRET", "")

def _claims(request: Request):
    authorization = request.headers.get("Authorization", "").strip()
    if not authorization.startswith("Bearer "):
        raise HTTPException(401, "未登录或令牌无效")
    if not _secret() or _secret().startswith("CHANGE_ME"):
        raise HTTPException(503, "未配置 AUTH_TOKEN_SECRET")
    token = authorization.removeprefix("Bearer ").strip()
    try:
        return verify_token(token, _secret())
    except ValueError:
        raise HTTPException(401, "未登录或令牌无效")

def teacher_can_access_student(teacher_id: str, student_id: str) -> bool:
    """教师只可访问自己班级的已审核学生，无班级时默认禁止。"""
    data = _load()
    owned = [c for c in data["classes"].values() if c.get("teacher_id") == str(teacher_id)]
    if not owned:
        return False
    owned_ids = {classroom.get("id") for classroom in owned}
    # ``S001`` 与 ``1`` 是同一学号，不能依赖字符串完全相等。
    from utils.student_id import parse_student_id
    try:
        numeric_id = parse_student_id(student_id)
    except HTTPException:
        numeric_id = None
    for account_id, user in data["users"].items():
        try:
            same_student = numeric_id is not None and parse_student_id(account_id) == numeric_id
        except HTTPException:
            same_student = account_id == str(student_id)
        if (same_student and user.get("role") == "student" and user.get("teacher_id") == str(teacher_id)
                and user.get("class_id") in owned_ids
                and user.get("approval_status", "approved") == "approved"):
            return True
    return False

def teacher_class_id(teacher_id: str):
    """教师本人创建的班级编号；尚未创建班级时返回 None。"""
    for classroom in _load()["classes"].values():
        if classroom.get("teacher_id") == str(teacher_id):
            return classroom.get("id")
    return None

def student_accounts() -> dict:
    """学号（兼容 S001/1）→ 账号与班级信息，供名单注册状态标注使用。"""
    from utils.student_id import parse_student_id
    data = _load()
    index = {}
    for account_id, user in data["users"].items():
        if user.get("role") != "student":
            continue
        classroom = data["classes"].get(user.get("class_id")) or {}
        info = {"user_id": account_id,
                "approval_status": user.get("approval_status", "approved"),
                "class_id": user.get("class_id"),
                "class_name": classroom.get("name")}
        # 试点期老账号的登录名可能不是学号，名单学号以 student_id 字段为准。
        try:
            index[parse_student_id(user.get("student_id") or account_id)] = info
        except HTTPException:
            index[str(user.get("student_id") or account_id)] = info
    return index

def account_for_student(index: dict, student_id):
    """按学号在账号索引中查注册信息；未注册返回 None。"""
    from utils.student_id import parse_student_id
    try:
        return index.get(parse_student_id(student_id))
    except HTTPException:
        return index.get(str(student_id))

def student_is_approved(student_id: str) -> bool:
    """兼容 S001/1 写法，待审核账号不得读取教学数据。"""
    from utils.student_id import parse_student_id
    try:
        numeric_id = parse_student_id(student_id)
    except HTTPException:
        numeric_id = None
    for account_id, user in _load()["users"].items():
        try:
            same_student = numeric_id is not None and parse_student_id(account_id) == numeric_id
        except HTTPException:
            same_student = account_id == str(student_id)
        if same_student and user.get("role") == "student":
            return user.get("approval_status", "approved") == "approved"
    return False

@router.post("/register")
@_account_transaction
def register(x: Credentials, request: Request):
    if len(x.password) < 8:
        raise HTTPException(400, "注册密码至少 8 位")
    if not x.user_id.strip() or x.user_id.strip() != x.user_id:
        raise HTTPException(400, "账号不能为空或带首尾空白")
    if x.role not in {"student", "teacher"}:
        raise HTTPException(400, "只能注册学生或教师账号")
    data = _load()
    if x.user_id in data["users"]:
        raise HTTPException(409, "账户已存在")
    if x.role == "student":
        from api.security import same_student_id
        if any(user.get("role") == "student" and same_student_id(account_id, x.user_id)
               for account_id, user in data["users"].items()):
            raise HTTPException(409, "该学号已经注册，请使用原账号登录")
    record = {"password_hash": hash_password(x.password), "role": x.role}
    if x.role == "teacher":
        invite = os.environ.get("TEACHER_INVITE_CODE", "").strip()
        if not invite or not secrets.compare_digest(x.invite_code.strip().encode(), invite.encode()):
            raise HTTPException(403, "教师注册需要有效的邀请码")
    else:
        code = x.invite_code.strip()
        if not code:
            raise HTTPException(403, "学生注册需要教师提供的有效班级邀请码")
        matched = next(((cid, item) for cid, item in data["classes"].items()
                        if secrets.compare_digest(str(item.get("invite_code", "")).encode(), code.encode())), None)
        if not matched:
            raise HTTPException(403, "学生注册需要教师提供的有效班级邀请码")
        dp = getattr(request.app.state, "data_processor", None)
        if dp is None:
            raise HTTPException(503, "学生名单尚未就绪，请稍后重试")
        # 必须与教师已导入的名单对应，防止用任意学号加入班级。
        if resolve_raw_student_id(x.user_id, dp) is None:
            raise HTTPException(403, "该学号不在已导入的学生名单中，请联系教师核对")
        class_id, classroom = matched
        record.update({"student_id": x.user_id, "class_id": class_id, "teacher_id": classroom["teacher_id"], "approval_status": "pending"})
    data["users"][x.user_id] = record
    _save(data)
    return {"user_id": x.user_id, "role": x.role, "class_id": record.get("class_id"), "approval_status": record.get("approval_status", "approved")}

@router.post("/login")
def login(x: Credentials):
    if not _secret() or _secret().startswith("CHANGE_ME"):
        raise HTTPException(503, "未配置 AUTH_TOKEN_SECRET")
    user = _load()["users"].get(x.user_id)
    if not user or not verify_password(x.password, user["password_hash"]):
        raise HTTPException(401, "账号或密码错误")
    if user.get("role") == "student" and user.get("approval_status", "approved") != "approved":
        raise HTTPException(403, "入班申请待审核，请联系教师，审核通过后再登录")
    return {"access_token": issue_token(x.user_id, user["role"], _secret()), "token_type": "bearer", "role": user["role"], "approval_status": user.get("approval_status", "approved")}

@router.get("/me")
def me(request: Request):
    claims = _claims(request)
    user = _load()["users"].get(str(claims.get("sub")), {})
    return {**claims, "class_id": user.get("class_id"), "teacher_id": user.get("teacher_id"), "approval_status": user.get("approval_status", "approved")}

@router.post("/classes")
@_account_transaction
def create_class(body: ClassCreate, request: Request):
    claims = _claims(request)
    if claims.get("role") not in {"teacher", "admin"}:
        raise HTTPException(403, "仅教师可创建班级")
    data = _load()
    if not body.name.strip():
        raise HTTPException(400, "班级名称不能为空")
    class_id = "class_" + secrets.token_urlsafe(6).replace("-", "").replace("_", "")
    invite_code = secrets.token_urlsafe(6).upper()
    data["classes"][class_id] = {"id": class_id, "name": body.name.strip(), "teacher_id": str(claims["sub"]), "invite_code": invite_code}
    _save(data)
    return {"id": class_id, "name": body.name.strip(), "invite_code": invite_code}

@router.get("/classes")
def list_classes(request: Request):
    claims = _claims(request)
    if claims.get("role") not in {"teacher", "admin"}:
        raise HTTPException(403, "仅教师可查看班级")
    data = _load()
    teacher_id = str(claims["sub"])
    rows = []
    for classroom in data["classes"].values():
        if claims.get("role") != "admin" and classroom.get("teacher_id") != teacher_id:
            continue
        members = [{"user_id": account_id, "approval_status": user.get("approval_status", "approved")}
                   for account_id, user in data["users"].items() if user.get("class_id") == classroom["id"]]
        count = sum(1 for user in members if user["approval_status"] == "approved")
        pending = [user for user in members if user["approval_status"] != "approved"]
        rows.append({"id": classroom["id"], "name": classroom["name"], "invite_code": classroom["invite_code"], "student_count": count, "pending_students": pending})
    return {"classes": rows}

@router.post("/classes/{class_id}/students/{student_id}/approve")
@_account_transaction
def approve_student(class_id: str, student_id: str, request: Request):
    claims = _claims(request)
    if claims.get("role") not in {"teacher", "admin"}:
        raise HTTPException(403, "仅教师可审核学生")
    data = _load()
    classroom = data["classes"].get(class_id)
    if not classroom:
        raise HTTPException(404, "班级不存在")
    if claims.get("role") != "admin" and classroom.get("teacher_id") != str(claims["sub"]):
        raise HTTPException(403, "不可审核其他教师班级的学生")
    user = data["users"].get(student_id)
    if not user or user.get("role") != "student" or user.get("class_id") != class_id:
        raise HTTPException(404, "该学生不在此班级")
    user["approval_status"] = "approved"
    _save(data)
    return {"user_id": student_id, "approval_status": "approved"}
