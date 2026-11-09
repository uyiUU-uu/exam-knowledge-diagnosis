"""Local model settings. Keys never appear in API responses or the static frontend."""
import json
import os
import threading
from urllib.parse import urlparse

from grading.llm_client import LLMClient, LLMConfig
from grading.model_payload import usable_key

PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "tutor_model_config.json")
LOCK = threading.RLock()
FIELDS = ("TUTOR_LLM_API_KEY", "TUTOR_LLM_BASE_URL", "TUTOR_LLM_MODEL",
          "TUTOR_VISION_API_KEY", "TUTOR_VISION_BASE_URL", "TUTOR_VISION_MODEL")


def validated_settings(values):
    current = settings()
    for key, value in values.items():
        if key not in FIELDS or not isinstance(value, str) or len(value) > 2000:
            raise ValueError("模型配置字段或长度无效")
        if not value.strip():
            continue  # Empty fields preserve previously saved values.
        value = value.strip()
        if key.endswith("API_KEY") and not usable_key(value):
            raise ValueError("密钥含空白、控制字符或省略标记，请复制完整原始密钥；不要补写或删除字符")
        if key.endswith("BASE_URL"):
            parsed = urlparse(value)
            local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
            if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or not (
                parsed.scheme == "https" or (parsed.scheme == "http" and local)
            ):
                raise ValueError("模型地址需要 HTTPS；本地模型可以使用 localhost 的 HTTP 地址")
            value = value.rstrip("/")
            if value.endswith("/chat/completions"):
                value = value[:-len("/chat/completions")]
        current[key] = value
    return current


def settings():
    with LOCK:
        try:
            with open(PATH, encoding="utf-8") as source:
                saved = json.load(source)
        except (OSError, ValueError):
            saved = {}
        return {key: saved.get(key) or os.getenv(key, "") for key in FIELDS}


def save_settings(values):
    with LOCK:
        current = validated_settings(values)
        os.makedirs(os.path.dirname(PATH), exist_ok=True)
        temporary = PATH + ".tmp"
        with open(temporary, "w", encoding="utf-8") as target:
            json.dump(current, target, ensure_ascii=False)
        os.chmod(temporary, 0o600)
        os.replace(temporary, PATH)


def llm_client():
    config = settings()
    return LLMClient(LLMConfig(
        api_key=config["TUTOR_LLM_API_KEY"] or os.getenv("GRADING_LLM_API_KEY"),
        base_url=config["TUTOR_LLM_BASE_URL"] or os.getenv("GRADING_LLM_BASE_URL", "https://api.deepseek.com/v1"),
        model=config["TUTOR_LLM_MODEL"] or os.getenv("GRADING_LLM_MODEL", "deepseek-chat"),
        purpose="tutor",
    ))


def status():
    config = settings()
    return {"llm_available": usable_key(llm_client().config.api_key),
            "vision_available": usable_key(config["TUTOR_VISION_API_KEY"]) and all(config[k] for k in FIELDS if k.startswith("TUTOR_VISION")),
            "connection_verified": False,
            "config": {key: (bool(config[key]) if key.endswith("API_KEY") else config[key]) for key in FIELDS},
            "avatar": "browser_animation", "video": "mock", "offline_available": True}
