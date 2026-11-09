"""Release unused decoded poses when no reviewed body actions are installed."""
from __future__ import annotations


def compact_stable_pose_cache(avatar, alpha, neutral, available):
    if len(avatar) != 5:
        raise ValueError("Invalid avatar cache")
    count = len(avatar[0])
    if not count or type(neutral) is not int or not 0 <= neutral < count:
        raise ValueError("Invalid avatar cache")
    if any(len(part) != count for part in avatar) or alpha and len(alpha) != count:
        raise ValueError("Avatar cache counts disagree")
    if available:
        return avatar, alpha, {"mode": "reviewed-motion-cache", "unique_pose_frames": count}
    # Keep source indices/profile geometry intact, but each slot points to the
    # same actual neutral pose. Do not rewrite any prepared cache on disk.
    compact = tuple([part[neutral]] * count for part in avatar)
    matte = [alpha[neutral]] * count if alpha else []
    return compact, matte, {"mode": "single-neutral-frame", "unique_pose_frames": 1}
