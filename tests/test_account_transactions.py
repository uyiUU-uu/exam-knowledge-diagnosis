"""Concurrent account mutations must retain every successful update."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from api.routers import auth
from fastapi import HTTPException


@pytest.mark.parametrize("operation", ["register", "class", "approve"])
def test_account_updates_are_complete_transactions(tmp_path, monkeypatch, operation):
    monkeypatch.setattr(auth, "PATH", str(tmp_path / "users.json"))
    monkeypatch.setattr(auth, "hash_password", lambda value: "test-hash")
    monkeypatch.setenv("TEACHER_INVITE_CODE", "TEST-INVITE")
    monkeypatch.setattr(auth, "_claims", lambda request: {"sub": "teacher", "role": "teacher"})
    auth._save({"users": {f"S{i:03}": {"role": "student", "class_id": "a", "approval_status": "pending"}
                          for i in range(1, 9)},
                "classes": {"a": {"id": "a", "teacher_id": "teacher"}}})
    original_load, original_save = auth._load, auth._save
    events = []

    def load():
        value = original_load()
        events.append("load")
        time.sleep(.015)  # widen the lost-update window in the original implementation
        return value

    def save(value):
        events.append("save")
        original_save(value)

    monkeypatch.setattr(auth, "_load", load)
    monkeypatch.setattr(auth, "_save", save)
    barrier = threading.Barrier(8)
    request = SimpleNamespace()

    def mutate(index):
        barrier.wait(timeout=5)
        if operation == "register":
            return auth.register(auth.Credentials(user_id=f"teacher-{index}", password="secret123",
                                                  role="teacher", invite_code="TEST-INVITE"), request)
        if operation == "class":
            return auth.create_class(auth.ClassCreate(name=f"class-{index}"), request)
        return auth.approve_student("a", f"S{index:03}", request)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(mutate, range(1, 9)))
    assert len(results) == 8
    assert events == ["load", "save"] * 8
    stored = original_load()
    if operation == "register":
        assert len(stored["users"]) == 16
    elif operation == "class":
        assert len(stored["classes"]) == 9
    else:
        assert all(user["approval_status"] == "approved" for user in stored["users"].values())


def test_concurrent_duplicate_registration_has_one_winner(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "PATH", str(tmp_path / "users.json"))
    monkeypatch.setattr(auth, "hash_password", lambda value: "test-hash")
    monkeypatch.setenv("TEACHER_INVITE_CODE", "TEST-INVITE")
    barrier = threading.Barrier(2)

    def register():
        barrier.wait(timeout=5)
        try:
            auth.register(auth.Credentials(user_id="teacher", password="secret123", role="teacher",
                                           invite_code="TEST-INVITE"), SimpleNamespace())
            return 200
        except HTTPException as error:
            return error.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: register(), range(2)))
    assert sorted(results) == [200, 409]
    assert list(auth._load()["users"]) == ["teacher"]
