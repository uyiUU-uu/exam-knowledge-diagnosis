"""首次运行时生成本地登录密钥，交互式创建管理员。

运行示例：python tools/create_admin.py --user-id admin
"""
from __future__ import annotations

import argparse
from copy import deepcopy
import getpass
import json
import os
from pathlib import Path
import secrets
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


def _ensure_login_config(path: Path) -> bool:
    """无配置时生成随机密钥。已有文件和外部环境变量都由部署者管理。"""
    secret = os.environ.get("AUTH_TOKEN_SECRET")
    if secret is None:
        try:
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            from dotenv import dotenv_values
            secret = dotenv_values(path, encoding="utf-8-sig").get("AUTH_TOKEN_SECRET")
        else:
            with os.fdopen(descriptor, "w", encoding="utf-8") as config:
                config.write("AUTH_REQUIRED=true\n")
                config.write(f"AUTH_TOKEN_SECRET={secrets.token_urlsafe(48)}\n")
                config.write("# 设置教师注册邀请码后重启服务，留空关闭教师注册。\n")
                config.write("TEACHER_INVITE_CODE=\n")
            return True
    if not secret or secret.startswith("CHANGE_ME") or len(secret.strip()) < 32:
        raise ValueError(
            '请检查环境变量或 .env 中的 AUTH_TOKEN_SECRET，使用至少 32 位的随机密钥。'
            '可运行 python -c "import secrets; print(secrets.token_urlsafe(48))" 生成。'
        )
    return False


def _strict_load(store):
    """状态文件损坏时直接报错，不采用接口层的「缺失即回退」。"""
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


def create_admin(user_id, password, *, store=None, config_path=None):
    """通过与认证接口相同的存储创建新账号。"""
    _validate(user_id, password)
    if store is None:
        from api.routers import auth
        store = auth
    from utils.passwords import hash_password
    data = _strict_load(store)
    if user_id in data["users"]:
        raise ValueError("该账号已存在；不会覆盖已有角色或密码")
    if config_path is not None and _ensure_login_config(config_path):
        print("已生成本地 .env 和随机登录密钥，请勿公开此文件。")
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
        create_admin(args.user_id, password, config_path=ROOT / ".env")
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
