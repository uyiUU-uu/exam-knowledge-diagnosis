"""Explicit local administrator provisioning; never runs on import or starts an API.

Run before starting the service: python tools/create_admin.py --user-id admin
Passwords are read twice with getpass. No password, hash or token is printed.
The current authentication API uses its JSON account store even in postgres mode.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
import getpass
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _validate(user_id, password):
    if not isinstance(user_id, str) or not user_id.strip() or len(user_id) > 80:
        raise ValueError("管理员账号必须为 1~80 字符")
    if user_id != user_id.strip() or any(ord(character) < 32 for character in user_id):
        raise ValueError("账号不能包含首尾空白或控制字符")
    if not isinstance(password, str) or not 8 <= len(password) <= 200:
        raise ValueError("密码必须为 8~200 字符，与现有登录规则一致")


def _strict_load(store):
    """Refuse corrupt state rather than the API's legacy missing-file fallback."""
    path = Path(store.PATH)
    if not path.exists():
        return {"users": {}, "classes": {}}
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("账号文件存在重复字段，请先修复")
            result[key] = value
        return result
    try:
        with path.open(encoding="utf-8-sig") as source:
            data = json.load(source, object_pairs_hook=unique_object)
    except (OSError, ValueError) as error:
        raise ValueError("账号文件无法安全读取，未写入任何账号") from error
    if not isinstance(data, dict) or not isinstance(data.get("users", {}), dict) or not isinstance(data.get("classes", {}), dict):
        raise ValueError("账号文件格式不正确，未写入任何账号")
    data.setdefault("users", {})
    data.setdefault("classes", {})
    return data


def create_admin(user_id, password, *, store=None):
    """Provision one new account through the same store as the authentication API.

    Call on a stopped local deployment. The JSON store supports single-process
    writes; existing user roles/passwords and class records are preserved.
    """
    _validate(user_id, password)
    if store is None:
        from api.routers import auth
        store = auth
    from utils.passwords import hash_password
    data = _strict_load(store)
    if user_id in data["users"]:
        raise ValueError("该账号已存在；不会覆盖已有角色或密码")
    updated = deepcopy(data)
    updated["users"][user_id] = {"password_hash": hash_password(password), "role": "admin"}
    store._save(updated)
    return {"user_id": user_id, "role": "admin"}


def main(argv=None):
    parser = argparse.ArgumentParser(description="服务启动前在本地显式创建管理员；不会覆盖已有账号")
    parser.add_argument("--user-id", required=True, help="新管理员账号（1~80字符）")
    args = parser.parse_args(argv)
    try:
        password = getpass.getpass("管理员密码（8~200字符，不回显）：")
        repeated = getpass.getpass("再次输入密码：")
        if password != repeated:
            raise ValueError("两次密码不一致，未创建账号")
        create_admin(args.user_id, password)
    except (ValueError, OSError, EOFError) as error:
        print("创建失败：" + str(error), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("已取消，未创建账号。", file=sys.stderr)
        return 1
    print("管理员账号已创建。请启动服务后通过现有登录入口登录。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
