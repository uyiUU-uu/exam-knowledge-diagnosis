"""Explicit local profile switch, preserving the previous selection for rollback.

Does not touch originals, model weights, services, credentials or web accounts.
Only allowlisted, completely prepared versions can be selected.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

if __package__:
    from .avatar_profile import PROFILE_IDS, VOICE_IDS, read_json, select_profile
else:
    from avatar_profile import PROFILE_IDS, VOICE_IDS, read_json, select_profile


def activate(root, avatar_id, voice):
    root = Path(root).resolve()
    selected = {"version": 1, "avatar_id": avatar_id, "voice": voice}
    _, _, descriptor = select_profile(root, selected)
    active = root / "active-avatar.json"
    if active.exists():
        previous = read_json(active, 4096)
        backup = root / "previous-avatar.json"
        # Never erase an existing recovery marker on a duplicate activation.
        if previous != selected:
            backup.write_text(json.dumps(previous, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary = root / "active-avatar.json.new"
    temporary.write_text(json.dumps(selected, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, active)
    return descriptor


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("D:/数字人"))
    parser.add_argument("--avatar", choices=sorted(PROFILE_IDS), required=True)
    parser.add_argument("--voice", choices=sorted(VOICE_IDS), default="windows")
    args = parser.parse_args()
    descriptor = activate(args.root, args.avatar, args.voice)
    print(json.dumps({"activated": descriptor, "restart_required": True, "originals_unchanged": True}, ensure_ascii=False))


if __name__ == "__main__":
    main()
