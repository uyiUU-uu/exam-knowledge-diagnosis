"""Administrator provisioning uses isolated state; never creates a real account."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools import create_admin
from utils.passwords import verify_password


def isolated_store(tmp_path, initial=None):
    path = tmp_path / "users.json"
    if initial is not None:
        path.write_text(json.dumps(initial), encoding="utf-8")
    def save(data):
        path.write_text(json.dumps(data), encoding="utf-8")
    return SimpleNamespace(PATH=str(path), _save=save), path


def test_create_admin_preserves_accounts_and_classes_and_uses_password_hash(tmp_path):
    original = {"users": {"teacher": {"role": "teacher", "password_hash": "old-hash"}}, "classes": {"class1": {"teacher_id": "teacher"}}}
    store, path = isolated_store(tmp_path, original)
    result = create_admin.create_admin("deploy-admin", "isolated-password", store=store)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert result == {"user_id": "deploy-admin", "role": "admin"}
    assert saved["users"]["teacher"] == original["users"]["teacher"]
    assert saved["classes"] == original["classes"]
    assert saved["users"]["deploy-admin"]["role"] == "admin"
    assert verify_password("isolated-password", saved["users"]["deploy-admin"]["password_hash"])
    assert "isolated-password" not in path.read_text(encoding="utf-8")


def test_existing_user_cannot_be_promoted_or_have_password_overwritten(tmp_path):
    store, path = isolated_store(tmp_path, {"users": {"existing": {"role": "student", "password_hash": "keep"}}, "classes": {}})
    before = path.read_bytes()
    with pytest.raises(ValueError, match="已存在"):
        create_admin.create_admin("existing", "new-password", store=store)
    assert path.read_bytes() == before


def test_provisioned_account_can_use_the_existing_authentication_store_and_login(tmp_path, monkeypatch):
    from api.routers import auth
    from utils.auth import verify_token
    monkeypatch.setattr(auth, "PATH", str(tmp_path / "users.json"))
    secret = "isolated-admin-provisioning-secret-32-characters"
    monkeypatch.setenv("AUTH_TOKEN_SECRET", secret)
    create_admin.create_admin("isolated-admin", "temporary-password")
    assert auth._load()["users"]["isolated-admin"]["role"] == "admin"
    result = auth.login(auth.Credentials(user_id="isolated-admin", password="temporary-password"))
    claims = verify_token(result["access_token"], secret)
    assert claims["sub"] == "isolated-admin" and claims["role"] == "admin"


@pytest.mark.parametrize("content", ['{bad json', '{"users":[]}', '{"users":{},"users":{"old":{}}}'])
def test_corrupt_or_duplicate_account_file_is_never_overwritten(tmp_path, content):
    store, path = isolated_store(tmp_path)
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError):
        create_admin.create_admin("new-admin", "test-password", store=store)
    assert path.read_text(encoding="utf-8") == content


@pytest.mark.parametrize("username,password", [("", "test-password"), (" space ", "test-password"), ("control\n", "test-password"), ("admin", "short"), ("admin", "x" * 201)])
def test_invalid_credentials_do_not_create_files(tmp_path, username, password):
    store, path = isolated_store(tmp_path)
    with pytest.raises(ValueError):
        create_admin.create_admin(username, password, store=store)
    assert not path.exists()


def test_cli_reads_password_with_getpass_and_never_outputs_secrets(monkeypatch, capsys):
    values = iter(["temporary-password", "temporary-password"])
    monkeypatch.setattr(create_admin.getpass, "getpass", lambda prompt: next(values))
    called = []
    monkeypatch.setattr(create_admin, "create_admin", lambda username, password: called.append(username))
    assert create_admin.main(["--user-id", "admin"]) == 0
    assert called == ["admin"]
    output = capsys.readouterr()
    assert "temporary-password" not in output.out + output.err
    assert "password_hash" not in output.out + output.err


def test_cli_mismatched_passwords_never_calls_the_account_store(monkeypatch, capsys):
    values = iter(["first-password", "other-password"])
    monkeypatch.setattr(create_admin.getpass, "getpass", lambda prompt: next(values))
    monkeypatch.setattr(create_admin, "create_admin", lambda *args: pytest.fail("Mismatched passwords must not write account state"))
    assert create_admin.main(["--user-id", "admin"]) == 1
    output = capsys.readouterr()
    assert "不一致" in output.err
    assert "first-password" not in output.out + output.err
