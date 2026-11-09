"""Private model setup and connection diagnostics, without real paid requests."""
import json
import sys
from types import SimpleNamespace

import pytest
import requests

import configure_deepseek
from tutor import runtime, connection
from tests.test_tutor_dialogue import client, headers


VALUES = {**configure_deepseek.defaults(), "TUTOR_LLM_API_KEY": "sk-test-only-not-real",
          "TUTOR_VISION_API_KEY": "sk-test-only-not-real"}


class Response:
    def __init__(self, status=200, body=None, content_type="application/json"):
        self.status_code = status
        self.headers = {"Content-Type": content_type}
        self.body = body if body is not None else {"choices": [{"message": {"content": "OK"}}]}
        self.content = json.dumps(self.body).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def json(self):
        return self.body


def no_network(*args, **kwargs):
    raise AssertionError("Unexpected network request")


@pytest.mark.parametrize("masked", ["sk-abc＊def", "sk-abc…def", "sk-abc...def", "sk-abc def"])
def test_masked_key_rejected_atomically_without_echo(client, monkeypatch, masked):
    runtime.save_settings(VALUES)
    before = runtime.settings()
    monkeypatch.setattr(connection.requests, "post", no_network)
    client.headers.update(headers("admin", "admin"))
    result = client.put("/api/tutor/config", json={"values": {"TUTOR_LLM_API_KEY": masked,
        "TUTOR_LLM_MODEL": "changed"}})
    assert result.status_code == 422
    assert masked not in result.text
    assert runtime.settings() == before


def test_missing_and_environment_masked_keys_do_not_send_requests(client, monkeypatch):
    monkeypatch.setattr(connection.requests, "post", no_network)
    assert connection.check_connection()["code"] == "missing_config"
    monkeypatch.setenv("TUTOR_LLM_API_KEY", "sk-mask…value")
    assert connection.check_connection()["code"] == "masked_key"
    assert runtime.status()["llm_available"] is False


@pytest.mark.parametrize("role", ["student", "teacher"])
def test_probe_requires_admin_before_any_network(client, monkeypatch, role):
    monkeypatch.setattr(connection.requests, "post", no_network)
    client.headers.update(headers("someone", role))
    assert client.post("/api/tutor/config/check", json={"values": VALUES, "kind": "llm"}).status_code == 403


def test_admin_can_check_unsaved_config_without_sending_student_records(client, monkeypatch):
    calls = []
    def post(url, **kwargs):
        calls.append((url, kwargs))
        return Response()
    monkeypatch.setattr(connection.requests, "post", post)
    client.headers.update(headers("admin", "admin"))
    before = runtime.settings()
    result = client.post("/api/tutor/config/check", json={"values": VALUES, "kind": "llm"})
    assert result.status_code == 200 and result.json()["ok"]
    assert runtime.settings() == before
    url, request = calls[0]
    assert url == "https://api.deepseek.com/chat/completions"
    assert request["allow_redirects"] is False
    assert request["timeout"] == (8, 25)
    assert request["json"]["thinking"] == {"type": "disabled"}
    assert request["json"]["messages"] == [{"role": "user", "content": "连接检测：请只回复 OK。"}]
    assert VALUES["TUTOR_LLM_API_KEY"] not in result.text


def test_vision_probe_uses_synthetic_image_and_normalizes_endpoint(client, monkeypatch):
    calls = []
    def post(url, **kwargs):
        calls.append((url, kwargs))
        return Response()
    monkeypatch.setattr(connection.requests, "post", post)
    assert connection.check_connection("vision", {**VALUES,
        "TUTOR_VISION_BASE_URL": "https://api.deepseek.com/chat/completions/"})["ok"]
    url, request = calls[0]
    assert url == "https://api.deepseek.com/chat/completions"
    content = request["json"]["messages"][0]["content"]
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert "PAPER1" not in json.dumps(request["json"])


@pytest.mark.parametrize("code", [400, 401, 402, 403, 404, 429, 500, 302])
def test_http_errors_never_return_upstream_secret_or_body(client, monkeypatch, code):
    monkeypatch.setattr(connection.requests, "post", lambda *a, **k: Response(code, {"error": VALUES["TUTOR_LLM_API_KEY"]}))
    result = connection.check_connection(values=VALUES)
    assert not result["ok"] and result["code"] == "http_" + str(code)
    assert VALUES["TUTOR_LLM_API_KEY"] not in json.dumps(result)


def test_governor_html_is_not_reported_as_key_failure(client, monkeypatch):
    monkeypatch.setattr(connection.requests, "post", lambda *a, **k: Response(
        body={"error": "Authentication Fails (governor)"}, content_type="text/html"))
    result = connection.check_connection(values=VALUES)
    assert result["code"] == "non_api_response"
    assert "governor" in result["message"]


@pytest.mark.parametrize("error,code", [(requests.Timeout, "timeout"), (requests.ConnectionError, "network_error")])
def test_network_exceptions_are_sanitized(client, monkeypatch, error, code):
    def fail(*a, **k):
        raise error("private " + VALUES["TUTOR_LLM_API_KEY"])
    monkeypatch.setattr(connection.requests, "post", fail)
    result = connection.check_connection(values=VALUES)
    assert result["code"] == code
    assert "private" not in json.dumps(result)


@pytest.mark.parametrize("body", [{}, {"choices": []}, {"choices": [{"message": {"content": None,
    "reasoning_content": "not an answer"}}]}, {"choices": [{"message": {"content": ""}}]}])
def test_empty_or_incompatible_answers_fail_probe(client, monkeypatch, body):
    monkeypatch.setattr(connection.requests, "post", lambda *a, **k: Response(body=body))
    assert connection.check_connection(values=VALUES)["code"] == "invalid_response"


def test_prepare_preserves_existing_credentials(client, monkeypatch, capsys):
    runtime.save_settings(VALUES)
    monkeypatch.setattr(sys, "argv", ["configure_deepseek.py", "--prepare"])
    assert configure_deepseek.main() == 0
    assert runtime.settings()["TUTOR_LLM_API_KEY"] == VALUES["TUTOR_LLM_API_KEY"]
    assert VALUES["TUTOR_LLM_API_KEY"] not in capsys.readouterr().out


def test_private_helper_rejects_noninteractive_and_masked_input(client, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["configure_deepseek.py"])
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: False))
    assert configure_deepseek.main() == 2
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(configure_deepseek.getpass, "getpass", lambda prompt: "sk-abc…def")
    monkeypatch.setattr(connection.requests, "post", no_network)
    assert configure_deepseek.main() == 2
    assert not runtime.settings()["TUTOR_LLM_API_KEY"]


def test_private_helper_saves_locally_and_checks_both_modes(client, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["configure_deepseek.py"])
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(configure_deepseek.getpass, "getpass", lambda prompt: VALUES["TUTOR_LLM_API_KEY"])
    calls = []
    def probe(kind, values):
        calls.append(kind)
        assert values["TUTOR_LLM_API_KEY"] == VALUES["TUTOR_LLM_API_KEY"]
        return {"ok": True, "message": "连接通过"}
    monkeypatch.setattr(connection, "check_connection", probe)
    assert configure_deepseek.main() == 0
    assert calls == ["llm", "vision"]
    assert runtime.settings()["TUTOR_VISION_API_KEY"] == VALUES["TUTOR_LLM_API_KEY"]
    assert VALUES["TUTOR_LLM_API_KEY"] not in capsys.readouterr().out


def test_demo_cannot_read_or_use_private_configuration(client, monkeypatch):
    runtime.save_settings(VALUES)
    monkeypatch.setenv("AUTH_REQUIRED", "false")
    monkeypatch.setattr(connection.requests, "post", no_network)
    assert client.post("/api/tutor/config/check", json={"values": VALUES}).status_code == 403
    assert client.put("/api/tutor/config", json={"values": VALUES}).status_code == 403
    status = client.get("/api/tutor/status").json()
    assert not status["can_configure"] and "config" not in status


def test_probe_cannot_reuse_stored_key_on_new_host(client, monkeypatch):
    runtime.save_settings(VALUES)
    monkeypatch.setattr(connection.requests, "post", no_network)
    result = connection.check_connection(values={"TUTOR_LLM_BASE_URL": "https://other.example/v1"})
    assert result["code"] == "key_required_for_host"


@pytest.mark.parametrize("value,expected", [
    ("", "empty"), ("  \t ", "empty"), ("sk-display***value", "star_warning"),
    ("sk-display…value", "masked"), ("\x16sk-not-a-real-key", "control"),
    ("sk-has space", "whitespace"), ("not-a-key", "prefix"),
    ("sk-", "length"), ("sk-" + "x" * 2000, "length"),
    ("  sk-test-only-not-real  ", None),
])
def test_private_input_diagnostics_only_return_categories(value, expected):
    assert configure_deepseek.key_issue(value) == expected


def test_console_retries_paste_failure_without_echo_or_premature_save(client, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["configure_deepseek.py"])
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    inputs = iter(["", "\x16sk-private-value", VALUES["TUTOR_LLM_API_KEY"]])
    monkeypatch.setattr(configure_deepseek.getpass, "getpass", lambda prompt: next(inputs))
    submitted = []
    monkeypatch.setattr(configure_deepseek, "save_and_check", lambda key, notify: submitted.append(key) or 0)
    assert configure_deepseek.main() == 0
    assert submitted == [VALUES["TUTOR_LLM_API_KEY"]]
    output = capsys.readouterr().out
    assert "没有收到密钥" in output and "控制字符" in output
    assert "sk-private-value" not in output and VALUES["TUTOR_LLM_API_KEY"] not in output


def test_gui_entry_does_not_require_terminal_or_automatically_probe(client, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["configure_deepseek.py", "--gui"])
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: False))
    monkeypatch.setattr(connection.requests, "post", no_network)
    monkeypatch.setattr(configure_deepseek, "run_gui", lambda: 2)
    assert configure_deepseek.main() == 2
    assert not runtime.settings()["TUTOR_LLM_API_KEY"]


def test_gui_launch_failure_does_not_print_exception_details(client, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["configure_deepseek.py", "--gui"])
    def unavailable():
        raise RuntimeError("private " + VALUES["TUTOR_LLM_API_KEY"])
    monkeypatch.setattr(configure_deepseek, "run_gui", unavailable)
    assert configure_deepseek.main() == 2
    output = capsys.readouterr().out
    assert "无法打开" in output
    assert "private" not in output and VALUES["TUTOR_LLM_API_KEY"] not in output


def test_three_invalid_attempts_never_save_or_call_provider(client, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["configure_deepseek.py"])
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    attempts = []
    def getpass(prompt):
        attempts.append(prompt)
        return "sk-private…value"
    monkeypatch.setattr(configure_deepseek.getpass, "getpass", getpass)
    monkeypatch.setattr(configure_deepseek, "save_and_check", no_network)
    assert configure_deepseek.main() == 2
    assert len(attempts) == 3
    assert "sk-private" not in capsys.readouterr().out


def test_terminal_cannot_hide_input_fails_closed(client, monkeypatch, capsys):
    import warnings
    monkeypatch.setattr(sys, "argv", ["configure_deepseek.py"])
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    def unhidden(prompt):
        warnings.warn("private warning", configure_deepseek.getpass.GetPassWarning)
        raise AssertionError("Must not fall back to visible input")
    monkeypatch.setattr(configure_deepseek.getpass, "getpass", unhidden)
    monkeypatch.setattr(configure_deepseek, "save_and_check", no_network)
    assert configure_deepseek.main() == 2
    output = capsys.readouterr().out
    assert "无法隐藏" in output and "private" not in output


def test_input_hint_distinguishes_display_mask_from_literal_mask_without_echo():
    real_value = VALUES["TUTOR_LLM_API_KEY"]
    good = configure_deepseek.input_hint(real_value)
    assert "显示的星号只是遮挡" in good and "仍需检测" in good
    assert real_value not in good
    masked_value = "sk-private***secret"
    bad = configure_deepseek.input_hint(masked_value)
    assert "实际复制内容含星号" in bad and "疑似" in bad and "不要删除星号" in bad
    assert masked_value not in bad and "private" not in bad


def test_key_management_link_does_not_send_credentials_or_autocreate_key(monkeypatch):
    import webbrowser
    opened = []
    monkeypatch.setattr(webbrowser, "open", lambda url: opened.append(url) or True)
    assert configure_deepseek.open_key_management()
    assert opened == ["https://platform.deepseek.com/api_keys"]


@pytest.mark.parametrize("status", [401, 402, 429])
def test_literal_stars_use_provider_validation_and_never_replace_old_key_on_failure(client, monkeypatch, status, capsys):
    runtime.save_settings(VALUES)
    before = runtime.settings()
    calls = []
    candidate = "sk-synthetic*star-only"
    def post(url, **kwargs):
        calls.append(kwargs)
        return Response(status, {"private": candidate})
    monkeypatch.setattr(connection.requests, "post", post)
    assert configure_deepseek.key_issue(candidate) == "star_warning"
    assert configure_deepseek.save_and_check(candidate, print) == 1
    assert calls[0]["headers"]["Authorization"] == "Bearer " + candidate
    assert len(calls) == 1
    assert runtime.settings() == before
    output = capsys.readouterr().out
    assert "原配置保持不变" in output and candidate not in output


def test_literal_stars_can_save_only_after_both_provider_checks_succeed(client, monkeypatch, capsys):
    candidate = "sk-synthetic*star-only"
    calls = []
    def post(url, **kwargs):
        assert runtime.settings()["TUTOR_LLM_API_KEY"] == ""
        calls.append(kwargs)
        return Response()
    monkeypatch.setattr(connection.requests, "post", post)
    assert configure_deepseek.save_and_check(candidate, print) == 0
    assert len(calls) == 2
    assert runtime.settings()["TUTOR_LLM_API_KEY"] == candidate
    assert runtime.llm_client().is_available()
    assert candidate not in capsys.readouterr().out


def test_star_candidate_timeout_preserves_existing_configuration(client, monkeypatch):
    runtime.save_settings(VALUES)
    before = runtime.settings()
    def timeout(*args, **kwargs):
        raise requests.Timeout("private credential")
    monkeypatch.setattr(connection.requests, "post", timeout)
    assert configure_deepseek.save_and_check("sk-synthetic*star-only", lambda message: None) == 1
    assert runtime.settings() == before


@pytest.mark.parametrize("status,expected", [(200, 200), (401, 422)])
def test_admin_star_save_checks_provider_before_persistence(client, monkeypatch, status, expected):
    runtime.save_settings(VALUES)
    client.headers.update(headers("admin", "admin"))
    before = runtime.settings()
    candidate = "sk-synthetic*star-only"
    monkeypatch.setattr(connection.requests, "post", lambda *args, **kwargs: Response(status))
    result = client.put("/api/tutor/config", json={"values": {"TUTOR_LLM_API_KEY": candidate}})
    assert result.status_code == expected
    assert candidate not in result.text
    if status == 401:
        assert runtime.settings() == before
    else:
        assert runtime.settings()["TUTOR_LLM_API_KEY"] == candidate
