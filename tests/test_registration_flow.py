"""在独立的账号文件上验证班级登记、教师审核和登录。"""
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.routers import auth


@pytest.fixture
def accounts(tmp_path, monkeypatch, dp):
    store = tmp_path / "users.json"
    monkeypatch.setattr(auth, "PATH", str(store))
    monkeypatch.setenv("AUTH_TOKEN_SECRET", "only-for-tests-" * 3)
    monkeypatch.setenv("TEACHER_INVITE_CODE", "课程测试")
    app = FastAPI()
    app.state.data_processor = dp
    app.include_router(auth.router)
    return TestClient(app), store


def test_registration_needs_approval_before_login(accounts):
    client, _ = accounts
    teacher = dict(user_id="course", password="test-pass", role="teacher", invite_code="课程测试")
    assert client.post("/api/auth/register", json=teacher).status_code == 200
    token = client.post("/api/auth/login", json=teacher).json()["access_token"]
    headers = {"Authorization": "Bearer " + token}
    url = "/api/auth/classes"
    assert client.post(url, json={"name": "  "}, headers=headers).status_code == 400
    group = client.post(url, json={"name": "示例班"}, headers=headers).json()
    student = dict(user_id="1", password="test-pass", invite_code=group["invite_code"])
    assert client.post("/api/auth/register", json=student).json()["approval_status"] == "pending"
    result = client.post("/api/auth/login", json=student)
    assert result.status_code == 403 and "access_token" not in result.json()
    assert client.post(f"{url}/{group['id']}/students/1/approve", headers=headers).status_code == 200
    assert client.post("/api/auth/login", json=student).json()["approval_status"] == "approved"


@pytest.mark.parametrize("broken", ["{", "[]", json.dumps({"users": []})])
def test_registration_preserves_damaged_account_file(accounts, broken):
    client, store = accounts
    store.write_text(broken, encoding="utf-8")
    teacher = dict(user_id="course", password="test-pass", role="teacher", invite_code="课程测试")
    assert client.post("/api/auth/register", json=teacher).status_code == 503
    assert store.read_text(encoding="utf-8") == broken
