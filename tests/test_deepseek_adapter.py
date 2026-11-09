"""Verify provider payloads and real response paths without network or private keys."""
import io
import json
from types import SimpleNamespace

import pytest
from PIL import Image

from grading.llm_client import LLMClient, LLMConfig
from grading.model_payload import is_official_deepseek, usable_key
from grading.rubric import RubricDimension
from grading import scan_engine
from tutor import vision, runtime


@pytest.fixture
def provider(monkeypatch):
    import requests
    calls = []
    response = SimpleNamespace(data={"choices": [{"message": {"content": "回答"}}]})
    response.raise_for_status = lambda: None
    response.json = lambda: response.data

    def post(url, **kwargs):
        calls.append((url, kwargs))
        return response

    monkeypatch.setattr(requests, "post", post)
    return calls, response


@pytest.mark.parametrize("base,expected", [
    ("https://api.deepseek.com", True),
    ("https://API.DEEPSEEK.COM:443/v1", True),
    ("https://api.deepseek.com.evil.example/v1", False),
    ("https://deepseek.proxy.example/v1", False),
    ("https://api.deepseek.com@evil.example/v1", False),
    ("https://user@api.deepseek.com/v1", False),
    ("https://api.deepseek.com:8443/v1", False),
    ("http://api.deepseek.com", False),
])
def test_official_host_is_exact_and_not_inferred_from_name(base, expected):
    assert is_official_deepseek(base) is expected


@pytest.mark.parametrize("key", [None, "", 123, "sk-abc＊xyz",
                                 "sk-abc…xyz", "sk-abc...xyz", "sk-abc•xyz", "sk-abc xyz"])
def test_masked_or_invalid_keys_stop_direct_chat_before_http(provider, key):
    calls, _ = provider
    client = LLMClient(LLMConfig(api_key=key))
    assert not usable_key(key) and not client.is_available()
    assert client._chat("老师", "这是直接调用，不能绕过可用性检查") is None
    assert calls == []


def test_tutor_disables_thinking_and_reads_answer_not_reasoning(provider):
    calls, response = provider
    response.data["choices"][0]["message"].update(
        content="因为数组下标从 0 开始。", reasoning_content="内部推理，不是答案")
    client = LLMClient(LLMConfig(api_key="test-only-key", base_url="https://api.deepseek.com/",
                                 model="deepseek-flash", purpose="tutor"))
    assert client._chat("错题辅导", "哪里错了？") == "因为数组下标从 0 开始。"
    url, kwargs = calls[0]
    assert url == "https://api.deepseek.com/chat/completions"
    assert kwargs["json"]["thinking"] == {"type": "disabled"}
    assert "response_format" not in kwargs["json"]  # Ordinary follow-up is not forced to JSON.
    assert kwargs["json"]["messages"][1]["content"] == "哪里错了？"


def test_formal_scoring_does_not_inherit_tutor_latency_policy(provider):
    calls, response = provider
    response.data["choices"][0]["message"]["content"] = '{"D001":{"score":0.7,"reason":"边界条件缺失"}}'
    # The same client can be borrowed by the grading subsystem.
    client = LLMClient(LLMConfig(api_key="test-only-key", base_url="https://api.deepseek.com/v1",
                                 model="deepseek-flash", purpose="tutor"))
    dim = RubricDimension("D001", "正确性", "correctness", "programming", [23], 1, "llm")
    result = client.score_dimensions({"stem": "计算和", "reference_answer": "参考代码"}, "作答", [dim])
    assert result["D001"] == {"score": .7, "reason": "边界条件缺失"}
    payload = calls[0][1]["json"]
    assert "thinking" not in payload  # Keep the provider's grading policy.
    assert "response_format" not in payload  # No unverified thinking + JSON combination.


def test_compatible_third_party_receives_no_deepseek_only_options(provider):
    calls, _ = provider
    client = LLMClient(LLMConfig(api_key="test-only-key", base_url="https://models.example/v1",
                                 model="deepseek-flash", purpose="tutor"))
    client._chat("只输出 JSON", "输入", json_mode=True)
    assert set(calls[0][1]["json"]) == {"model", "messages", "temperature"}


@pytest.mark.parametrize("message", [
    {"content": None, "reasoning_content": "未完成的推理"},
    {"content": [{"text": "非预期格式"}]},
    {"content": "   "},
])
def test_incomplete_or_nontext_response_is_not_presented_as_answer(provider, message):
    _, response = provider
    response.data = {"choices": [{"message": message}]}
    client = LLMClient(LLMConfig(api_key="test-only-key"))
    assert client._chat("老师", "输入") is None


@pytest.fixture
def png():
    output = io.BytesIO()
    Image.new("RGB", (16, 16), "white").save(output, format="PNG")
    return output.getvalue()


@pytest.mark.parametrize("key", ["sk-legacy＊key", "sk-legacy…key"])
def test_legacy_masked_vision_config_blocks_photo_and_scan(provider, png, monkeypatch, key):
    calls, _ = provider
    # Simulates already-stored env/JSON values, bypassing the new-save validator.
    monkeypatch.setattr(runtime, "settings", lambda: {
        "TUTOR_VISION_API_KEY": key, "TUTOR_VISION_BASE_URL": "https://api.deepseek.com",
        "TUTOR_VISION_MODEL": "deepseek-flash"})
    monkeypatch.setenv("TUTOR_VISION_TIMEOUT", "60")
    cfg = vision.VisionConfig()
    assert not cfg.is_available()
    assert not vision.recognize_question(png, "image/png", cfg)["ok"]
    assert not scan_engine.capability_status()["vision_available"]
    data, error = scan_engine._vision_json([png], "转录 JSON")
    assert data is None and "未配置" in error
    assert calls == []


def test_photo_uses_image_url_nonthinking_json_and_preserves_original_answer(provider, png):
    calls, response = provider
    response.data["choices"][0]["message"]["content"] = json.dumps(
        {"text": "循环条件", "student_answer": "i <= n", "options": None, "kp_candidates": []})
    cfg = SimpleNamespace(api_key="test-only-key", base_url="https://api.deepseek.com",
                          model="deepseek-flash", timeout=90, is_available=lambda: True)
    result = vision.recognize_question(png, "image/png", cfg)
    assert result["ok"] and result["student_answer"] == "i <= n"
    payload = calls[0][1]["json"]
    assert payload["thinking"] == {"type": "disabled"}
    assert payload["response_format"] == {"type": "json_object"}
    assert payload["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_scan_transcription_uses_same_options_and_rejects_malformed_response(provider, png, monkeypatch):
    calls, response = provider
    # All settings are synthetic; no real configuration file is read.
    monkeypatch.setattr(scan_engine, "capability_status", lambda: {"vision_available": True})
    monkeypatch.setattr(runtime, "settings", lambda: {
        "TUTOR_VISION_API_KEY": "test-only-key", "TUTOR_VISION_BASE_URL": "https://api.deepseek.com/v1",
        "TUTOR_VISION_MODEL": "deepseek-flash"})
    response.data["choices"][0]["message"]["content"] = '{"items": [{"answer": "i <= n"}]}'
    result, error = scan_engine._vision_json([png], "只转录 JSON")
    assert not error and result["items"][0]["answer"] == "i <= n"
    payload = calls[0][1]["json"]
    assert payload["thinking"] == {"type": "disabled"}
    assert payload["response_format"] == {"type": "json_object"}
    response.data["choices"][0]["message"]["content"] = "不是 JSON"
    result, error = scan_engine._vision_json([png], "只转录 JSON")
    assert result is None and "格式无效" in error


def test_photo_incomplete_response_is_a_clear_failure(provider, png):
    _, response = provider
    response.data["choices"][0]["message"]["content"] = None
    cfg = SimpleNamespace(api_key="test-only-key", base_url="https://api.deepseek.com",
                          model="deepseek-flash", timeout=90, is_available=lambda: True)
    result = vision.recognize_question(png, "image/png", cfg)
    assert not result["ok"] and "调用失败" in result["reason"]
