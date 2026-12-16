"""首次部署、登录配置和启动器的回归检查。"""
import json
import secrets

import pytest
from dotenv import dotenv_values
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

import start
from api import API_MESSAGE, SOFTWARE_NAME, SOFTWARE_VERSION
from api.routers import auth
from api.security import require_admin
from tools import create_admin


def test_first_admin_login(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("AUTH_TOKEN_SECRET", raising=False)
    monkeypatch.setattr(create_admin, "ROOT", tmp_path)
    monkeypatch.setattr(auth, "PATH", str(tmp_path / "users.json"))
    password = secrets.token_urlsafe(12)
    monkeypatch.setattr(create_admin.getpass, "getpass", lambda prompt: password)
    assert create_admin.main(["--user-id", "admin"]) == 0

    config_path = tmp_path / ".env"
    config = dotenv_values(config_path)
    secret = config["AUTH_TOKEN_SECRET"]
    assert len(secret) >= 32
    assert config["AUTH_REQUIRED"] == "true"
    assert config["TEACHER_INVITE_CODE"] == ""
    output = capsys.readouterr().out
    assert secret not in output and password not in output
    assert password not in (tmp_path / "users.json").read_text(encoding="utf-8")

    # 再次设置管理员不能更改密钥，已创建的账号不可覆盖。
    assert create_admin.main(["--user-id", "admin"]) == 1
    assert create_admin.main(["--user-id", "second"]) == 0
    assert dotenv_values(config_path) == config
    for key, value in config.items():
        monkeypatch.setenv(key, value)
    app = FastAPI()
    app.include_router(auth.router)
    client = TestClient(app)
    login = client.post("/api/auth/login", json={"user_id": "admin", "password": password})
    assert login.status_code == 200
    headers = {"Authorization": "Bearer " + login.json()["access_token"]}
    assert client.get("/api/auth/me", headers=headers).json()["role"] == "admin"


@pytest.mark.parametrize("invalid", ["", "too-short", "CHANGE_ME_TO_A_RANDOM_32_CHARACTER_SECRET"])
def test_invalid_existing_config_preserved(tmp_path, monkeypatch, invalid):
    monkeypatch.delenv("AUTH_TOKEN_SECRET", raising=False)
    monkeypatch.setattr(auth, "PATH", str(tmp_path / "users.json"))
    path = tmp_path / ".env"
    content = f"AUTH_TOKEN_SECRET={invalid}\n"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="AUTH_TOKEN_SECRET"):
        create_admin.create_admin("admin", secrets.token_urlsafe(12), config_path=path)
    assert path.read_text(encoding="utf-8") == content
    assert not (tmp_path / "users.json").exists()


def test_external_secret_never_written_to_disk(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTH_TOKEN_SECRET", secrets.token_urlsafe(48))
    path = tmp_path / ".env"
    assert not create_admin._ensure_login_config(path)
    assert not path.exists()


@pytest.mark.parametrize("value", [None, "", "true", "flase", "0"])
def test_admin_access_requires_login_by_default(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("AUTH_REQUIRED", raising=False)
    else:
        monkeypatch.setenv("AUTH_REQUIRED", value)
    request = Request({"type": "http", "headers": []})
    with pytest.raises(HTTPException) as exc:
        require_admin(request)
    assert exc.value.status_code == 401
    monkeypatch.setenv("AUTH_REQUIRED", "false")
    assert require_admin(request)["role"] == "demo"


def test_launcher_reuses_matching_version_only(monkeypatch):
    from api.server import app, root
    assert (app.title, app.version) == (SOFTWARE_NAME, SOFTWARE_VERSION)
    info = root()
    assert info == {"message": API_MESSAGE, "version": SOFTWARE_VERSION, "docs": "/docs"}

    def local_read(url, content_type, limit):
        if url == start.BACKEND_READY_URL:
            return json.dumps(info).encode()
        return (start.BASE_DIR / "frontend/index.html").read_bytes()

    monkeypatch.setattr(start, "_public_bytes", local_read)
    assert start.backend_healthy()
    info["version"] = "V0.9"
    assert not start.backend_healthy()
