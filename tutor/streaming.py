"""Cancellable tutor-only OpenAI-compatible streaming, with bounded public output.

No raw upstream error body, credentials, or reasoning delta is ever forwarded.
The async transport closes on task cancellation, so an interrupted turn does not
occupy a worker thread or hold a lesson lock while the provider finishes.
"""
import asyncio
import json
from urllib.parse import urlparse

from grading.model_payload import provider_options, usable_key

MAX_OUTPUT_CHARS = 12000
MAX_WIRE_CHARS = 2_000_000
MAX_FRAME_CHARS = 262144
TOTAL_TIMEOUT = 60


class TutorStreamError(Exception):
    def __init__(self, code="stream_unavailable", message="讲解连接暂不可用，请稍后重试。"):
        self.code = code
        self.message = message
        super().__init__(message)


class _PublicAnswer:
    """Do not let an upstream echo leak our credential, even across deltas."""
    def __init__(self, secret):
        self.secret = secret
        self.pending = ""

    def add(self, content):
        self.pending = (self.pending + content).replace(self.secret, "[私密信息已隐藏]")
        held = 0
        for count in range(min(len(self.pending), len(self.secret) - 1), 0, -1):
            if self.pending.endswith(self.secret[:count]):
                held = count
                break
        public = self.pending[:-held] if held else self.pending
        self.pending = self.pending[-held:] if held else ""
        return public

    def flush(self):
        public = "[私密信息已隐藏]" if len(self.pending) >= 3 else self.pending
        self.pending = ""
        return public


def _endpoint(config):
    try:
        base = config.base_url.rstrip("/")
        parsed = urlparse(base)
        local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        if (not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment
                or not (parsed.scheme == "https" or parsed.scheme == "http" and local)):
            raise ValueError()
        # Some administrators paste the full endpoint rather than the base URL.
        return base if base.endswith("/chat/completions") else base + "/chat/completions"
    except (AttributeError, TypeError, ValueError):
        raise TutorStreamError("invalid_config", "讲解模型地址无效，请管理员检查配置。") from None


async def _bounded_lines(response):
    """Bound unfinished SSE lines instead of buffering an unbounded aiter_lines."""
    pending = ""
    received = 0
    async for fragment in response.aiter_text():
        received += len(fragment)
        if received > MAX_WIRE_CHARS:
            raise TutorStreamError("response_limit", "本次讲解内容过长，请缩短问题后重试。")
        pieces = (pending + fragment).split("\n")
        pending = pieces.pop()
        if len(pending) > MAX_FRAME_CHARS:
            raise TutorStreamError("response_limit", "本次讲解内容过长，请缩短问题后重试。")
        for line in pieces:
            if len(line) > MAX_FRAME_CHARS:
                raise TutorStreamError("response_limit", "本次讲解内容过长，请缩短问题后重试。")
            yield line.rstrip("\r")
    if pending:
        yield pending.rstrip("\r")


async def answer_chunks(llm, system, user):
    """Yield only completed answer deltas; EOF without completion is a failure."""
    config = getattr(llm, "config", None)
    if not config or not usable_key(getattr(config, "api_key", None)):
        raise TutorStreamError("missing_config", "尚未配置可用的实时讲解模型。")
    endpoint = _endpoint(config)
    try:
        import httpx
    except ImportError:
        raise TutorStreamError("missing_transport", "实时讲解组件未安装，请管理员检查服务依赖。") from None
    try:
        payload = {"model": config.model, "messages": [{"role": "system", "content": system},
                   {"role": "user", "content": user}], "stream": True,
                   "temperature": min(max(float(getattr(config, "temperature", 0.3)), 0), 2),
                   "max_tokens": 2000}
    except (AttributeError, TypeError, ValueError):
        raise TutorStreamError("invalid_config", "讲解模型配置无效，请管理员检查配置。") from None
    # Never inherit a formal-grading purpose or expose reasoning tokens.
    payload.update(provider_options(config.base_url, purpose="tutor"))
    headers = {"Authorization": "Bearer " + config.api_key, "Content-Type": "application/json",
               "Accept": "text/event-stream"}
    output_chars = 0
    completed = False
    public_answer = _PublicAnswer(config.api_key)
    try:
        async with asyncio.timeout(TOTAL_TIMEOUT):
            async with httpx.AsyncClient(follow_redirects=False, timeout=httpx.Timeout(20, connect=8)) as client:
                async with client.stream("POST", endpoint, json=payload, headers=headers) as response:
                    if response.status_code != 200:
                        raise TutorStreamError("provider_unavailable", "讲解服务暂不可用，请稍后重试或联系管理员。")
                    if "text/event-stream" not in response.headers.get("content-type", "").lower():
                        raise TutorStreamError("invalid_response", "讲解服务未返回实时回答，请检查模型配置。")
                    async for line in _bounded_lines(response):
                        if not line.startswith("data:"):
                            continue
                        value = line[5:].strip()
                        if value == "[DONE]":
                            completed = True
                            break
                        if not value:
                            continue
                        try:
                            frame = json.loads(value)
                            choices = frame.get("choices", [])
                            if not isinstance(choices, list):
                                raise ValueError()
                            # Usage-only frames and keepalives may contain no choice.
                            if not choices:
                                if "error" in frame:
                                    raise ValueError()
                                continue
                            choice = choices[0]
                            delta = choice.get("delta", {})
                            content = delta.get("content")
                            finish = choice.get("finish_reason")
                        except (ValueError, TypeError, KeyError, AttributeError):
                            raise TutorStreamError("invalid_response", "实时回答格式异常，请稍后重试。") from None
                        if content is not None and not isinstance(content, str):
                            raise TutorStreamError("invalid_response", "实时回答格式异常，请稍后重试。")
                        if content:
                            output_chars += len(content)
                            if output_chars > MAX_OUTPUT_CHARS:
                                raise TutorStreamError("response_limit", "本次讲解内容过长，请缩短问题后重试。")
                            public = public_answer.add(content)
                            if public:
                                yield public
                        if finish == "stop":
                            completed = True
                        elif finish:
                            raise TutorStreamError("incomplete_response", "本次回答未完整生成，请缩短问题后重试。")
                    if not completed or not output_chars:
                        raise TutorStreamError("incomplete_response", "实时回答未完整返回，请稍后重试。")
                    remaining = public_answer.flush()
                    if remaining:
                        yield remaining
    except TutorStreamError:
        raise
    except (TimeoutError, httpx.TimeoutException):
        raise TutorStreamError("timeout", "老师回答等待超时，请稍后重试。") from None
    except httpx.HTTPError:
        raise TutorStreamError("network_error", "讲解连接中断，请稍后重试。") from None
    except (TypeError, ValueError, AttributeError, KeyError):
        raise TutorStreamError("invalid_response", "实时回答格式异常，请稍后重试。") from None


def event(name, payload):
    """Single-line SSE JSON is safe for embedded newlines in C code and speech."""
    return "event: " + name + "\ndata: " + json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n\n"
