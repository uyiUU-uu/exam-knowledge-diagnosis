"""Provider-specific options without changing compatible third-party APIs."""
import re
from urllib.parse import urlparse


def usable_key(value) -> bool:
    """Format is safe to send, not proof of authentication; ASCII * is opaque."""
    return bool(isinstance(value, str) and value
                and not re.search(r"[\s＊•…\x00-\x1f\x7f]", value) and "..." not in value)


def is_official_deepseek(base_url: str) -> bool:
    """Match the actual API host, never a model name or hostname substring."""
    try:
        parsed = urlparse(base_url)
        return (parsed.scheme == "https" and parsed.hostname == "api.deepseek.com"
                and parsed.port in (None, 443)
                and not parsed.username and not parsed.password)
    except (TypeError, ValueError):
        return False


def provider_options(base_url: str, *, purpose: str = "grading",
                     json_mode: bool = False) -> dict:
    """Disable thinking for latency-sensitive tutoring/transcription only.

    Formal grading keeps the provider's existing thinking policy. JSON mode is
    opt-in and only sent to the official service whose support was verified.
    """
    if not is_official_deepseek(base_url):
        return {}
    options = {}
    if purpose in {"tutor", "transcription"}:
        options["thinking"] = {"type": "disabled"}
    if json_mode:
        options["response_format"] = {"type": "json_object"}
    return options
