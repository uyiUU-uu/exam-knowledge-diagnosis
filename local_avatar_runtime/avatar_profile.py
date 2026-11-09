"""Local allowlisted avatar selection; never accept paths from the browser.

The original photo is the default and remains a recoverable profile. A moving
profile is enabled only by an explicit local marker after preparation/QA. The
public descriptor contains geometry/enums, never source paths or recordings.
"""
from __future__ import annotations

import json
from pathlib import Path

PROFILE_IDS = {"teacher_photo_v1", "teacher_video_v1"}
VOICE_IDS = {"windows", "personal-gpt-sovits"}
MAX_FRAMES = 300


def read_json(path: Path, limit=65536):
    with path.open("rb") as source:
        value = source.read(limit + 1)
    if len(value) > limit:
        raise ValueError("Local profile metadata exceeds bound")
    result = json.loads(value)
    if not isinstance(result, dict):
        raise ValueError("Invalid local profile metadata")
    return result


def select_profile(root: Path, selection=None):
    root = root.resolve()
    marker = root / "active-avatar.json"
    selected = selection if selection is not None else (read_json(marker, 4096) if marker.exists() else {
        "avatar_id": "teacher_photo_v1", "voice": "windows"})
    if (not isinstance(selected, dict) or type(selected.get("avatar_id")) is not str
            or type(selected.get("voice")) is not str
            or selected.get("avatar_id") not in PROFILE_IDS or selected.get("voice") not in VOICE_IDS
            or set(selected) - {"avatar_id", "voice", "version"}
            or type(selected.get("version", 1)) is not int or selected.get("version", 1) != 1):
        raise ValueError("Unknown local avatar/voice selection")
    avatar_id, voice = selected["avatar_id"], selected["voice"]
    directory = root / "LiveTalking/data/avatars" / avatar_id
    info = read_json(directory / "ready.json", 131072)
    size = info.get("size")
    if (not isinstance(size, list) or len(size) != 2
            or any(type(value) is not int for value in size)
            or not 240 <= size[0] <= 720 or not 320 <= size[1] <= 960
            or size[0] % 2 or size[1] % 2):
        raise ValueError("Invalid prepared avatar geometry")
    descriptor = {"profile_id": avatar_id, "voice": voice,
                  "layout": "rgb-video-v1", "width": size[0], "height": size[1],
                  "frame_count": 1, "source_fps": 25}
    if avatar_id == "teacher_video_v1":
        count, fps = info.get("frame_count"), info.get("source_fps")
        if (info.get("avatar_id") != avatar_id or type(count) is not int
                or not 2 <= count <= MAX_FRAMES or type(fps) is not int or fps != 25
                or info.get("status") != "ready" or info.get("completion_validated") is not True
                or count * size[0] * size[1] * 4 > 600 * 1048576):
            raise ValueError("Moving avatar is not prepared")
        for folder in ("full_imgs", "mask", "alpha"):
            expected = {f"{index:08d}.png" for index in range(count)}
            if {file.name for file in (directory / folder).glob("*.png")} != expected:
                raise ValueError("Incomplete prepared moving avatar")
        descriptor.update(layout="rgb-alpha-side-by-side-v1", frame_count=count)
        motion_range(info, count)
    if voice == "personal-gpt-sovits" and not (root / "personal-voice/ready.json").is_file():
        raise ValueError("Personal voice is not prepared")
    return directory, info, descriptor


def motion_range(info, count):
    """Reviewed local cache bounds; never supplied by an RTC/browser request."""
    start, end = info.get("loop_start", 0), info.get("loop_end", count - 1)
    if (type(start) is not int or type(end) is not int or not 0 <= start <= end < count):
        raise ValueError("Invalid prepared motion loop")
    return start, end


def motion_index(count, base, source, loop_start=0, loop_end=None):
    """Only forward recorded motion; no reverse gestures or fabricated frames."""
    if (type(count) is not int or not 1 <= count <= MAX_FRAMES
            or type(base) is not int or base < 0 or type(source) is not int or source < 0):
        raise ValueError("Invalid bounded motion index")
    end = count - 1 if loop_end is None else loop_end
    start, end = motion_range({"loop_start": loop_start, "loop_end": end}, count)
    position = base + source
    # Preserve the real opening motion once, then reuse a reviewed, forward-only
    # range whose start/end have matching neutral poses. Never reverse gestures.
    return position if position <= end else start + (position - end - 1) % (end - start + 1)
