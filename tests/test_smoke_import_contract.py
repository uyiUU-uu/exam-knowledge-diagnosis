"""The optional live smoke driver must be inert during normal pytest collection."""
from pathlib import Path
import runpy
import urllib.request


ROOT = Path(__file__).resolve().parents[1]


def test_importing_live_smoke_does_not_send_requests_or_exit(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Importing a smoke driver must not contact a live service")
    monkeypatch.setattr(urllib.request, "urlopen", forbidden)
    namespace = runpy.run_path(str(ROOT / "tests/e2e_smoke_test.py"), run_name="smoke_import_probe")
    assert callable(namespace["main"])
    assert namespace["results"] == []


def test_default_smoke_excludes_report_generation_and_exposure_writes(monkeypatch):
    namespace = runpy.run_path(str(ROOT / "tests/e2e_smoke_test.py"), run_name="smoke_import_probe")
    requests = []
    def fake_call(method, path, body=None, timeout=15):
        requests.append((method, path))
        content = b"x" * 10001 if path == "/frontend/index.html" else b"{}"
        return 200, 0, content
    monkeypatch.setitem(namespace["main"].__globals__, "call", fake_call)
    assert namespace["main"]([]) == 0
    assert not any(path.startswith("/api/report/") or path.startswith("/api/recommend/practice/") for _, path in requests)
    assert all(method == "GET" for method, _ in requests)
