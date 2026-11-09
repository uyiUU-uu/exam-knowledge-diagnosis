"""Synthetic startup checks: no services, keys, private data or paid calls."""
import hashlib
import io
import json
from pathlib import Path

import pytest

import start as launcher


class Response(io.BytesIO):
    def __init__(self, content, *, status=200, content_type="application/json"):
        super().__init__(content)
        self.status = status
        self.headers = {"Content-Type": content_type}
        self.sizes = []

    def read(self, size=-1):
        self.sizes.append(size)
        return super().read(size)


class Process:
    def __init__(self, exit_code=None):
        self.exit_code = exit_code
        self.terminated = False

    def poll(self):
        return self.exit_code

    def terminate(self):
        self.terminated = True


class Clock:
    value = 0

    def monotonic(self):
        return self.value

    def sleep(self, seconds):
        self.value += seconds


def mock_http(monkeypatch, responses):
    calls, handlers = [], []

    class Opener:
        def open(self, url, **kwargs):
            calls.append((url, kwargs))
            value = responses[url]
            if isinstance(value, Exception):
                raise value
            return value

    def build(*values):
        handlers.extend(values)
        return Opener()

    monkeypatch.setattr(launcher.urllib.request, "build_opener", build)
    return calls, handlers


def synthetic_index(monkeypatch, tmp_path, content=b"<html>synthetic current classroom</html>"):
    (tmp_path / "frontend").mkdir()
    (tmp_path / "frontend/index.html").write_bytes(content)
    monkeypatch.setattr(launcher, "BASE_DIR", tmp_path)
    return content


def test_backend_requires_public_app_identity_and_exact_current_checkout(monkeypatch, tmp_path):
    index = synthetic_index(monkeypatch, tmp_path)
    root = Response(json.dumps({"message": launcher.BACKEND_MESSAGE, "docs": "/docs"}).encode())
    frontend = Response(index, content_type="text/html; charset=utf-8")
    calls, handlers = mock_http(monkeypatch, {launcher.BACKEND_READY_URL: root, launcher.FRONTEND_URL: frontend})
    assert launcher.backend_healthy() is True
    assert calls == [(launcher.BACKEND_READY_URL, {"timeout": 2}), (launcher.FRONTEND_URL, {"timeout": 2})]
    assert root.sizes == [4097] and frontend.sizes == [launcher.MAX_FRONTEND_BYTES + 1]
    assert all(url.startswith("http://127.0.0.1:8001/") for url, _ in calls)
    assert any(isinstance(handler, launcher.urllib.request.ProxyHandler) and handler.proxies == {} for handler in handlers)
    assert any(isinstance(handler, launcher._NoRedirect) for handler in handlers)


@pytest.mark.parametrize("value", [None, [], True, {"message": "Other server", "docs": "/docs"},
                                   {"message": launcher.BACKEND_MESSAGE},
                                   {"message": launcher.BACKEND_MESSAGE, "docs": "https://untrusted.example"}])
def test_other_backend_never_reads_frontend_or_private_routes(monkeypatch, value):
    root = Response(json.dumps(value).encode())
    calls, _ = mock_http(monkeypatch, {launcher.BACKEND_READY_URL: root})
    assert launcher.backend_healthy() is False
    assert len(calls) == 1


@pytest.mark.parametrize("content", [b"null", b"{broken", b"\xff", b"[" * 1500 + b"0" + b"]" * 1500])
def test_malformed_root_is_quiet(monkeypatch, content, capsys):
    mock_http(monkeypatch, {launcher.BACKEND_READY_URL: Response(content)})
    assert launcher.backend_healthy() is False
    assert capsys.readouterr().out == ""


def test_same_product_from_old_or_other_checkout_is_not_reused(monkeypatch, tmp_path):
    synthetic_index(monkeypatch, tmp_path)
    mock_http(monkeypatch, {
        launcher.BACKEND_READY_URL: Response(json.dumps({"message": launcher.BACKEND_MESSAGE, "docs": "/docs"}).encode()),
        launcher.FRONTEND_URL: Response(b"<html>old interface</html>", content_type="text/html"),
    })
    assert launcher.backend_healthy() is False


@pytest.mark.parametrize("status,content_type", [(302, "application/json"), (500, "application/json"),
                                                (200, "text/html"), (200, "application/json-untrusted")])
def test_public_probe_rejects_http_failure_and_wrong_type_without_read(monkeypatch, status, content_type):
    response = Response(b"synthetic-private-error", status=status, content_type=content_type)
    mock_http(monkeypatch, {launcher.BACKEND_READY_URL: response})
    assert launcher.backend_healthy() is False
    assert response.sizes == []


def test_public_probe_is_bounded_and_never_prints_private_errors(monkeypatch, capsys):
    mock_http(monkeypatch, {launcher.BACKEND_READY_URL: Response(b"x" * 4097)})
    assert launcher.backend_healthy() is False
    mock_http(monkeypatch, {launcher.BACKEND_READY_URL: OSError("synthetic-secret")})
    assert launcher.backend_healthy() is False
    assert "synthetic-secret" not in capsys.readouterr().out


def test_redirects_are_disabled_instead_of_followed_to_another_host():
    request = launcher.urllib.request.Request(launcher.BACKEND_READY_URL)
    for code in [301, 302, 303, 307, 308]:
        assert launcher._NoRedirect().redirect_request(request, None, code, "redirect", {}, "https://untrusted.example/") is None


def test_new_backend_is_hidden_and_loopback_only(monkeypatch, tmp_path):
    monkeypatch.setattr(launcher, "BASE_DIR", tmp_path)
    seen = []
    process = Process()
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda *a, **kw: seen.append((a, kw)) or process)
    python = tmp_path / "python.exe"
    assert launcher.start_backend(python) is process
    args, kwargs = seen[0]
    assert args[0] == [str(python), "-m", "uvicorn", "api.server:app", "--host", "127.0.0.1", "--port", "8001"]
    assert kwargs["creationflags"] == launcher.BACKGROUND_FLAGS
    assert kwargs["cwd"] == str(tmp_path)
    assert kwargs["stdin"] == launcher.subprocess.DEVNULL
    assert "shell" not in kwargs
    assert kwargs["env"]["KMP_DUPLICATE_LIB_OK"] == "TRUE"
    assert (tmp_path / "data/runtime-logs/desktop-backend.log").is_file()


def test_healthy_backend_is_reused_even_when_requested_python_is_missing(monkeypatch):
    monkeypatch.setattr(launcher, "backend_healthy", lambda: True)
    monkeypatch.setattr(launcher, "start_backend", lambda *_: pytest.fail("must not spawn duplicate backend"))
    assert launcher.ensure_backend(Path("synthetic-missing-python.exe"), 1) is True


def test_unknown_occupied_backend_port_is_never_spawned_or_stopped(monkeypatch, capsys):
    monkeypatch.setattr(launcher, "backend_healthy", lambda: False)
    monkeypatch.setattr(launcher, "port_in_use", lambda _port: True)
    monkeypatch.setattr(launcher, "start_backend", lambda *_: pytest.fail("must not spawn on unknown port"))
    assert launcher.ensure_backend(Path("synthetic-python.exe"), 1) is False
    assert "未停止任何进程" in capsys.readouterr().out


def test_backend_missing_python_fails_without_spawn(monkeypatch, tmp_path):
    monkeypatch.setattr(launcher, "backend_healthy", lambda: False)
    monkeypatch.setattr(launcher, "port_in_use", lambda _port: False)
    monkeypatch.setattr(launcher, "start_backend", lambda *_: pytest.fail("missing runtime must not spawn"))
    assert launcher.ensure_backend(tmp_path / "missing.exe", 1) is False


def test_backend_wait_is_bounded_and_does_not_kill_loading_service(monkeypatch):
    clock, process = Clock(), Process()
    monkeypatch.setattr(launcher.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(launcher.time, "sleep", clock.sleep)
    monkeypatch.setattr(launcher, "backend_healthy", lambda: False)
    assert launcher.wait_backend(3, process) is False
    assert clock.value == 3 and process.terminated is False
    assert launcher.wait_backend(3, Process(1)) is False
    assert clock.value == 3


def test_backend_spawn_errors_are_not_echoed(monkeypatch, tmp_path, capsys):
    python = tmp_path / "python.exe"
    python.touch()
    monkeypatch.setattr(launcher, "backend_healthy", lambda: False)
    monkeypatch.setattr(launcher, "port_in_use", lambda _port: False)
    def fail(*_args):
        raise OSError("synthetic-private-error")
    monkeypatch.setattr(launcher, "start_backend", fail)
    assert launcher.ensure_backend(python, 1) is False
    assert "synthetic-private-error" not in capsys.readouterr().out


def test_healthy_avatar_is_reused_without_spawn(monkeypatch):
    monkeypatch.setattr(launcher.avatar_launcher, "healthy", lambda: True)
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda *_a, **_k: pytest.fail("must not duplicate worker"))
    assert launcher.ensure_avatar(Path("D:/synthetic-avatar"), 1) is True


def test_unknown_avatar_port_is_not_stopped_or_overwritten(monkeypatch, capsys):
    monkeypatch.setattr(launcher.avatar_launcher, "healthy", lambda: False)
    monkeypatch.setattr(launcher, "port_in_use", lambda _port: True)
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda *_a, **_k: pytest.fail("must not spawn unknown port"))
    assert launcher.ensure_avatar(Path("D:/synthetic-avatar"), 1) is False
    assert "未停止任何进程" in capsys.readouterr().out


def test_avatar_invokes_existing_isolated_hidden_launcher_no_keys(monkeypatch, tmp_path):
    root, calls = tmp_path / "avatar", []
    states = iter([False, False, True])
    monkeypatch.setattr(launcher.avatar_launcher, "healthy", lambda: next(states))
    monkeypatch.setattr(launcher, "port_in_use", lambda _port: False)
    monkeypatch.setenv("UNKNOWN_CREDENTIAL", "synthetic-secret")
    monkeypatch.setenv("HTTPS_PROXY", "https://synthetic-proxy")
    monkeypatch.setenv("TUTOR_LLM_API_KEY", "synthetic-key")
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda *a, **k: calls.append((a, k)) or Process(0))
    assert launcher.ensure_avatar(root, 7) is True
    args, kwargs = calls[0]
    assert args[0] == [launcher.sys.executable, str(launcher.BASE_DIR / "local_avatar_runtime/start.py"),
                       "--root", str(root), "--timeout", "7"]
    assert kwargs["creationflags"] == launcher.BACKGROUND_FLAGS
    assert kwargs["stdin"] == kwargs["stdout"] == kwargs["stderr"] == launcher.subprocess.DEVNULL
    assert all(key not in kwargs["env"] for key in ["UNKNOWN_CREDENTIAL", "HTTPS_PROXY", "TUTOR_LLM_API_KEY"])
    assert "shell" not in kwargs


def test_avatar_helper_exit_zero_does_not_fake_ready(monkeypatch):
    monkeypatch.setattr(launcher.avatar_launcher, "healthy", lambda: False)
    monkeypatch.setattr(launcher, "port_in_use", lambda _port: False)
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda *_a, **_k: Process(0))
    assert launcher.ensure_avatar(Path("D:/synthetic-avatar"), 1) is False


def test_avatar_wait_timeout_ends_only_own_helper_not_worker(monkeypatch):
    clock, process = Clock(), Process()
    monkeypatch.setattr(launcher.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(launcher.time, "sleep", clock.sleep)
    monkeypatch.setattr(launcher.avatar_launcher, "healthy", lambda: False)
    monkeypatch.setattr(launcher, "port_in_use", lambda _port: False)
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda *_a, **_k: process)
    assert launcher.ensure_avatar(Path("D:/synthetic-avatar"), 1) is False
    assert clock.value == 11 and process.terminated is True


def test_fingerprint_url_changes_with_current_index(monkeypatch, tmp_path):
    content = synthetic_index(monkeypatch, tmp_path)
    assert launcher.frontend_url() == f"{launcher.FRONTEND_URL}?launch={hashlib.sha256(content).hexdigest()[:12]}"
    assert launcher.frontend_url() != launcher.FRONTEND_URL


def mock_main(monkeypatch, *, backend=True, avatar=True):
    calls = []
    monkeypatch.setattr(launcher, "ensure_backend", lambda *a: calls.append(("backend", a)) or backend)
    monkeypatch.setattr(launcher, "ensure_avatar", lambda *a: calls.append(("avatar", a)) or avatar)
    monkeypatch.setattr(launcher, "frontend_url", lambda: "http://127.0.0.1:8001/frontend/index.html?launch=synthetic")
    monkeypatch.setattr(launcher.webbrowser, "open", lambda url: calls.append(("browser", url)) or True)
    return calls


def test_main_defaults_to_text_discussion_without_avatar_probe_or_start(monkeypatch, capsys):
    calls = mock_main(monkeypatch, avatar=False)
    assert launcher.main([]) == 0
    assert [call[0] for call in calls] == ["backend", "browser"]
    output = capsys.readouterr().out
    assert "答卷纠错和文字答疑" in output and "[警告]" not in output


def test_main_with_avatar_opens_browser_only_after_both_service_checks(monkeypatch):
    calls = mock_main(monkeypatch)
    assert launcher.main(["--with-avatar"]) == 0
    assert [call[0] for call in calls] == ["backend", "avatar", "browser"]


def test_main_avatar_failure_keeps_text_lessons_and_reports_degraded_exit(monkeypatch, capsys):
    calls = mock_main(monkeypatch, avatar=False)
    assert launcher.main(["--with-avatar"]) == 2
    assert [call[0] for call in calls] == ["backend", "avatar", "browser"]
    assert "文字解析和课堂阅读" in capsys.readouterr().out


def test_main_backend_failure_never_starts_avatar_or_opens_browser(monkeypatch):
    calls = mock_main(monkeypatch, backend=False)
    assert launcher.main(["--with-avatar"]) == 1
    assert [call[0] for call in calls] == ["backend"]


def test_main_no_browser_is_suitable_for_safe_integration_checks(monkeypatch):
    calls = mock_main(monkeypatch)
    assert launcher.main(["--no-browser"]) == 0
    assert [call[0] for call in calls] == ["backend"]


def test_main_with_avatar_no_browser_preserves_opt_in_service_checks(monkeypatch):
    calls = mock_main(monkeypatch)
    assert launcher.main(["--with-avatar", "--no-browser"]) == 0
    assert [call[0] for call in calls] == ["backend", "avatar"]


def test_avatar_settings_alone_do_not_enable_optional_worker(monkeypatch, tmp_path):
    calls = mock_main(monkeypatch)
    assert launcher.main(["--avatar-root", str(tmp_path), "--avatar-timeout", "1", "--no-browser"]) == 0
    assert [call[0] for call in calls] == ["backend"]


def test_main_browser_failure_keeps_service_success_and_prints_manual_url(monkeypatch, capsys):
    mock_main(monkeypatch)
    def fail(_url):
        raise OSError("synthetic-private-error")
    monkeypatch.setattr(launcher.webbrowser, "open", fail)
    assert launcher.main([]) == 0
    output = capsys.readouterr().out
    assert "手动访问" in output and "synthetic-private-error" not in output


@pytest.mark.parametrize("value", ["0", "-1", "601", "invalid"])
def test_timeout_options_are_bounded(monkeypatch, value):
    calls = mock_main(monkeypatch)
    with pytest.raises(SystemExit) as exc:
        launcher.main(["--avatar-timeout", value])
    assert exc.value.code == 2 and calls == []


def test_batch_is_thin_shared_launcher_without_old_backend_command():
    batch = (launcher.BASE_DIR / "start.bat").read_text(encoding="utf-8")
    assert 'start.py" %*' in batch
    assert "C_EDU_PYTHON" in batch
    assert "uvicorn" not in batch and "0.0.0.0" not in batch
    assert "LAUNCH_EXIT" in batch and "pause" in batch
