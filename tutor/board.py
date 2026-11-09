"""Separate concise teaching notes from spoken narration.

Board offsets use JavaScript UTF-16 coordinates into the unchanged ``script``.
Missing notes never fall back to displaying the narration. Default notes appear
only after their step has actually finished playing.
"""
import copy
import re
from typing import Any, Dict, Iterable, List


_TITLES = {
    "intro": "本题目标", "concept": "关键概念", "key_point": "关键规则",
    "common_mistake": "易错点", "example": "解题步骤", "summary": "结论",
}
_MAX_ITEMS = 12
_MAX_TEXT = 400
_MAX_CODE = 6000
_FENCED_BLOCK = re.compile(
    r"^[ \t]*(\x60{3,}|~{3,})([^\r\n]*)\r?\n(.*?)^[ \t]*\1[ \t]*(?=\r?$)",
    flags=re.S | re.M | re.I,
)


def utf16_length(text: str) -> int:
    """Count browser string units, including astral symbols as two units."""
    return sum(2 if ord(char) > 0xFFFF else 1 for char in text)


def _reveal_boundaries(text: str):
    # A whole sentence/line is a conservative explicit anchor. A guessed word
    # offset, a split surrogate, or zero must never release an unheard result.
    boundaries = set()
    consumed = 0
    for index, char in enumerate(text):
        consumed += 2 if ord(char) > 0xFFFF else 1
        if char in "。！？；\n" or char in ".!?;" and (
                index + 1 == len(text) or text[index + 1].isspace()):
            boundaries.add(consumed)
    boundaries.add(consumed)
    return boundaries


def normalize_steps(steps: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Copy lesson steps into the board contract without changing narration.

    Legacy steps receive a finite title and empty notes. Invalid item offsets
    fall back to step completion, rather than being clamped to an early point.
    """
    if not isinstance(steps, (list, tuple)):
        return []
    normalized = []
    for source in steps:
        if not isinstance(source, dict):
            continue
        step = copy.deepcopy(source)
        script = step.get("script", "")
        script = script if isinstance(script, str) else str(script or "")
        step["script"] = script
        title = step.get("board_title")
        if not isinstance(title, str) or not title.strip():
            step_type = step.get("type")
            title = _TITLES.get(step_type, "解题步骤") if isinstance(step_type, str) else "解题步骤"
        step["board_title"] = title.strip().splitlines()[0][:40]
        # The speech queue skips trailing whitespace-only parts. Its final
        # completion marker is the last audible source unit, not raw length.
        end = utf16_length(script.rstrip())
        boundaries = _reveal_boundaries(script.rstrip())
        items = []
        raw_items = step.get("board_items")
        if script.strip() and isinstance(raw_items, list):
            for item in raw_items[:_MAX_ITEMS]:
                if not isinstance(item, dict):
                    continue
                text = item.get("text")
                kind = item.get("kind", "text")
                if (not isinstance(text, str) or not text.strip()
                        or not isinstance(kind, str) or kind not in {"text", "code"}):
                    continue
                text = text.strip()
                if len(text) > (_MAX_CODE if kind == "code" else _MAX_TEXT):
                    # Do not clip prose or split executable code into fragments.
                    continue
                offset = item.get("reveal_after")
                if type(offset) is not int or offset <= 0 or offset > end or offset not in boundaries:
                    offset = end
                items.append({"text": text, "kind": kind, "reveal_after": offset})
        # Preserve writing order even if a provider supplies reversed anchors.
        previous = 0
        for item in items:
            item["reveal_after"] = max(previous, item["reveal_after"])
            previous = item["reveal_after"]
        step["board_items"] = items
        normalized.append(step)
    return normalized


def ensure_script_board(script: Dict[str, Any]) -> Dict[str, Any]:
    """Return a copy of a saved lesson with normalized board fields."""
    if not isinstance(script, dict):
        return {"steps": []}
    result = copy.deepcopy(script)
    result["steps"] = normalize_steps(result.get("steps", []))
    return result


def board_step(step_type: str, script: str, *, title: str = None,
               texts: Iterable[str] = (), code: str = None, kp_ids=None) -> Dict[str, Any]:
    """Build trusted static notes with completion anchors, independent of speech."""
    step = {"type": step_type, "script": script,
            "board_title": title or _TITLES.get(step_type, "解题步骤"),
            "board_items": [{"text": text, "kind": "text"} for text in texts]}
    if code:
        step["code"] = code
        step["board_items"].append({"text": code, "kind": "code"})
    if kp_ids is not None:
        step["kp_ids"] = list(kp_ids)
    return normalize_steps([step])[0]


def evidence_notes(value: Any) -> List[str]:
    """Use short complete statements from a separate trusted evidence field.

    This never receives or summarizes ``script``. Oversized statements remain
    available in the full analysis instead of becoming clipped board prose.
    """
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return []
    text = str(value).strip()
    if not text:
        return []
    # Any complete fenced block is kept out of prose, including unsupported
    # languages; only explicitly recognized C blocks become code below.
    text = _FENCED_BLOCK.sub("", text)
    clauses = re.split(r"[\n。；]+", text)
    return [clause.strip() for clause in clauses if 0 < len(clause.strip()) <= 100][:4]


def evidence_code(value: Any):
    """Retain a whole explicitly fenced code block, never infer code from prose."""
    if not isinstance(value, str):
        return None
    for match in _FENCED_BLOCK.finditer(value):
        if match.group(2).strip().lower() not in {"", "c", "cpp", "c++"}:
            continue
        code = match.group(3).strip()
        if 0 < len(code) <= _MAX_CODE:
            return code
    return None
