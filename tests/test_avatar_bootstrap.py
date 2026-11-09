"""Offline tests for official wheel selection and clean runtime environment."""
import io
import json
from pathlib import Path

import pytest

from local_avatar_runtime import fetch_cuda_wheels as wheels
from local_avatar_runtime import start as launcher
from local_avatar_runtime.smoke_media import face_geometry


class Response(io.BytesIO):
    def __init__(self, content, headers=None, status=200):
        super().__init__(content)
        self.headers = headers or {}
        self.status = status


HEALTH = {"ready": True, "protocol": "c-edu-local-avatar-v1", "provider": "musetalk", "local_only": True}


def mock_health(monkeypatch, content=None, *, status=200, content_type="application/json", error=None):
    """Exercise only synthetic bytes; no worker, startup, key or portrait reads."""
    calls, handlers, sizes = [], [], []
    class HealthResponse(Response):
        def read(self, size=-1):
            sizes.append(size)
            return super().read(size)
    class Opener:
        def open(self, url, **kwargs):
            calls.append((url, kwargs))
            if error:
                raise error
            return HealthResponse(content if content is not None else json.dumps(HEALTH).encode(),
                                  {"Content-Type": content_type}, status)
    def build(*values):
        handlers.extend(values)
        return Opener()
    monkeypatch.setattr(launcher.urllib.request, "build_opener", build)
    return calls, handlers, sizes


def test_health_requires_complete_private_worker_protocol_and_fixed_loopback(monkeypatch, capsys):
    calls, handlers, sizes = mock_health(monkeypatch)
    assert launcher.healthy() is True
    assert calls == [("http://127.0.0.1:8010/local/health", {"timeout": 2})]
    assert sizes == [4097]
    assert any(isinstance(handler, launcher.urllib.request.ProxyHandler) and handler.proxies == {} for handler in handlers)
    assert any(isinstance(handler, launcher._NoRedirect) for handler in handlers)
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("changed", [
    {"ready": False}, {"ready": 1}, {"ready": "true"}, {"protocol": "unknown"},
    {"provider": "other"}, {"provider": None}, {"local_only": False}, {"local_only": 1},
])
def test_health_rejects_invalid_fields_without_exposing_reason(monkeypatch, changed, capsys):
    value = {**HEALTH, **changed, "reason": "synthetic-private-service-error",
             "path": "D:/private-runtime-diagnostics"}
    mock_health(monkeypatch, json.dumps(value).encode())
    assert launcher.healthy() is False
    captured = capsys.readouterr()
    assert "synthetic-private" not in captured.out + captured.err


@pytest.mark.parametrize("missing", ["ready", "protocol", "provider", "local_only"])
def test_health_rejects_incomplete_protocol(monkeypatch, missing):
    value = {key: val for key, val in HEALTH.items() if key != missing}
    mock_health(monkeypatch, json.dumps(value).encode())
    assert launcher.healthy() is False


@pytest.mark.parametrize("body", [b"null", b"[]", b"true", b"123", b'"text"', b'{broken', b'\xff',
                                  b'[' * 1500 + b'0' + b']' * 1500])
def test_health_invalid_or_non_dict_json_is_not_a_startup_exception(monkeypatch, body):
    mock_health(monkeypatch, body)
    assert launcher.healthy() is False


def test_health_json_reads_are_bounded_and_exact_four_kib_is_allowed(monkeypatch):
    value = json.dumps(HEALTH).encode()
    _, _, sizes = mock_health(monkeypatch, value + b" " * (4096 - len(value)))
    assert launcher.healthy() is True and sizes == [4097]
    _, _, sizes = mock_health(monkeypatch, value + b" " * (4097 - len(value)))
    assert launcher.healthy() is False and sizes == [4097]


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308, 401, 500])
def test_health_non_200_never_reads_body_or_follows_location(monkeypatch, status):
    calls, _, sizes = mock_health(monkeypatch, b"synthetic-private-error", status=status)
    assert launcher.healthy() is False and len(calls) == 1 and sizes == []


def test_health_redirect_handler_replaces_default_and_declines_all_redirects():
    opener = launcher.urllib.request.build_opener(launcher.urllib.request.ProxyHandler({}), launcher._NoRedirect())
    redirects = [handler for handler in opener.handlers if isinstance(handler, launcher.urllib.request.HTTPRedirectHandler)]
    assert len(redirects) == 1 and isinstance(redirects[0], launcher._NoRedirect)
    request = launcher.urllib.request.Request("http://127.0.0.1:8010/local/health")
    for status in (301, 302, 303, 307, 308):
        assert redirects[0].redirect_request(request, None, status, "redirect", {}, "https://untrusted.example/") is None


@pytest.mark.parametrize("content_type", ["text/html", "", "text/plain", "text/html; note=application/json", "application/json-incorrect"])
def test_health_rejects_non_json_content_types(monkeypatch, content_type):
    _, _, sizes = mock_health(monkeypatch, content_type=content_type)
    assert launcher.healthy() is False and sizes == []


def test_health_accepts_json_content_type_parameters_and_ignores_extra_reason(monkeypatch, capsys):
    value = {**HEALTH, "reason": "synthetic-private-reason", "detail": {"private": "config"}}
    mock_health(monkeypatch, json.dumps(value).encode(), content_type="Application/JSON; charset=utf-8")
    assert launcher.healthy() is True
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("error", [OSError("synthetic-private-connection-error"), TimeoutError("private-timeout")])
def test_health_connection_failures_are_quiet_and_do_not_abort_startup(monkeypatch, error, capsys):
    calls, _, sizes = mock_health(monkeypatch, error=error)
    assert launcher.healthy() is False and len(calls) == 1 and sizes == []
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""


def test_official_wheel_selects_exact_gpu_python_platform_and_sha(monkeypatch):
    digest = "a" * 64
    wrong = 'torch-2.9.1%2Bcu128-cp313-cp313-win_amd64.whl'
    correct = 'torch-2.9.1%2Bcu128-cp312-cp312-win_amd64.whl'
    content = f'<a href="{wrong}#sha256={digest}">wrong</a><a href="https://download-r2.pytorch.org/whl/cu128/{correct}#sha256={digest}">correct</a>'
    seen = []
    def open_response(value, **kwargs):
        seen.append(value)
        if isinstance(value, str):
            return Response(content.encode())
        assert value.full_url.startswith('https://download.pytorch.org/whl/cu128/')
        assert value.get_header('Range') == 'bytes=0-0'
        return Response(b'X', {'Content-Range': 'bytes 0-0/100'}, 206)
    monkeypatch.setattr(wheels.urllib.request, 'urlopen', open_response)
    entry = wheels.metadata('torch', '2.9.1')
    assert entry['sha256'] == digest
    assert entry['size'] == 100
    assert entry['name'] == correct.replace('%2B', '+')
    assert len(seen) == 2


@pytest.mark.parametrize('url', [
    'https://untrusted.example/whl/torch-2.9.1%2Bcu128-cp312-cp312-win_amd64.whl#sha256=' + 'a' * 64,
    'http://download.pytorch.org/whl/torch-2.9.1%2Bcu128-cp312-cp312-win_amd64.whl#sha256=' + 'a' * 64,
    'https://download.pytorch.org/whl/torch-2.9.1%2Bcu128-cp312-cp312-win_amd64.whl',
])
def test_untrusted_or_unhashed_wheel_never_requests_artifact(monkeypatch, url):
    calls = []
    def open_response(value, **kwargs):
        calls.append(value)
        return Response(f'<a href="{url}">wheel</a>'.encode())
    monkeypatch.setattr(wheels.urllib.request, 'urlopen', open_response)
    with pytest.raises(RuntimeError):
        wheels.metadata('torch', '2.9.1')
    assert len(calls) == 1


def test_clean_worker_env_does_not_inherit_keys_or_anaconda_openmp(monkeypatch):
    private_names = ['TUTOR_LLM_API_KEY', 'AUTH_TOKEN_SECRET', 'DEMO_PASSWORD',
                     'KMP_DUPLICATE_LIB_OK', 'DEEPSEEK_KEY', 'UNKNOWN_CREDENTIAL',
                     'GOOGLE_APPLICATION_CREDENTIALS', 'HTTPS_PROXY', 'UNRELATED_CONFIG']
    for name in private_names:
        monkeypatch.setenv(name, 'synthetic-only')
    monkeypatch.setenv('TEMP', 'synthetic-required-temp')
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES', '0')
    monkeypatch.setenv('PATH', 'synthetic-anaconda-path')
    monkeypatch.setenv('PYTHONPATH', 'synthetic-shared-site-packages')
    environment = launcher.runtime_environment(Path('D:/avatar-test'))
    assert all(name not in environment for name in private_names)
    assert environment['TEMP'] == 'synthetic-required-temp'
    assert environment['CUDA_VISIBLE_DEVICES'] == '0'
    assert 'synthetic-anaconda-path' not in environment['PATH']
    assert 'PYTHONPATH' not in environment
    assert environment['PYTHONNOUSERSITE'] == '1'
    assert environment['PYTHONUTF8'] == '1'


def test_smoke_roi_metadata_matches_width_height_order(tmp_path):
    import json
    metadata = tmp_path / 'LiveTalking/data/avatars/teacher_photo_v1/ready.json'
    metadata.parent.mkdir(parents=True)
    metadata.write_text(json.dumps({'size': [540, 720], 'face_box': [100, 150, 440, 600]}))
    assert face_geometry(tmp_path) == ([540, 720], [100, 150, 440, 600])
    metadata.write_text(json.dumps({'size': [540, 720], 'face_box': [100, 150, 600, 700]}))
    assert face_geometry(tmp_path) is None
