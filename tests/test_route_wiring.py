"""HTTP wiring checks catch regressions invisible to direct function unit tests."""
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.routers import kg
from utils.auth import issue_token


def test_no_request_object_is_exposed_as_http_query_parameter():
    from api.server import app
    schema = app.openapi()
    assert "/api/scan/jobs" in schema["paths"]
    broken = []
    for path, operations in schema["paths"].items():
        for method, operation in operations.items():
            if isinstance(operation, dict):
                for param in operation.get("parameters", []):
                    if param.get("name") == "request":
                        broken.append((path, method))
    assert broken == []


def test_teacher_cannot_mutate_admin_knowledge_graph(monkeypatch):
    monkeypatch.setenv("AUTH_REQUIRED", "true")
    monkeypatch.setenv("AUTH_TOKEN_SECRET", "route-test-secret")
    app = FastAPI()
    app.include_router(kg.router)
    # No KG state is supplied: authorization must run before any write.
    client = TestClient(app)
    headers = {"Authorization": "Bearer " + issue_token("teacher", "teacher", "route-test-secret")}
    assert client.delete("/api/kg/nodes/7", headers=headers).status_code == 403
