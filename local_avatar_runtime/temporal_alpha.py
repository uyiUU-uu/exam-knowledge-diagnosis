"""CPU-only motion-gated person-matte stabilization; source pixels stay intact.

The three-frame median is allowed only where the *recorded RGB* is nearly
unchanged against both neighbours. Real moving hands/contours keep the current
frame's own matte. First/last frames stay untouched, and the recorded motion
loop is deliberately not wrapped across a different pose. This is a bounded
startup operation, never a per-RTC-frame inference or a new video generator.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

MAX_FRAMES = 300
MAX_PIXELS = 1048576
MAX_SOURCE_BYTES = 600 * 1048576
RGB_STATIC_THRESHOLD = 12
METHOD = "rgb-static-median-3-v1"


def _threshold(value):
    if type(value) is not int or not 0 <= value <= 16:
        raise ValueError("Invalid bounded RGB-static threshold")
    return value


def _validate_frame(rgb, alpha, expected_shape=None):
    import numpy as np

    if (not isinstance(rgb, np.ndarray) or not isinstance(alpha, np.ndarray)
            or rgb.dtype != np.uint8 or alpha.dtype != np.uint8
            or alpha.ndim != 2 or rgb.shape != (*alpha.shape, 3)
            or not all(alpha.shape) or alpha.size > MAX_PIXELS
            or (expected_shape is not None and alpha.shape != expected_shape)):
        raise ValueError("Invalid bounded RGB/person-matte geometry or dtype")
    return alpha.shape


def stabilize_frame(rgb_previous, rgb_current, rgb_next,
                    alpha_previous, alpha_current, alpha_next,
                    threshold=RGB_STATIC_THRESHOLD):
    """Return a new uint8 matte; do not mutate any of the six input arrays."""
    import numpy as np

    threshold = _threshold(threshold)
    shape = _validate_frame(rgb_current, alpha_current)
    _validate_frame(rgb_previous, alpha_previous, shape)
    _validate_frame(rgb_next, alpha_next, shape)
    # uint8 maximum-minus-minimum avoids signed casts/large float temporaries.
    previous_delta = np.max(np.maximum(rgb_previous, rgb_current)
                            - np.minimum(rgb_previous, rgb_current), axis=2)
    next_delta = np.max(np.maximum(rgb_next, rgb_current)
                        - np.minimum(rgb_next, rgb_current), axis=2)
    stationary = (previous_delta <= threshold) & (next_delta <= threshold)
    median = np.maximum(np.minimum(alpha_previous, alpha_current),
                        np.minimum(np.maximum(alpha_previous, alpha_current), alpha_next))
    return np.where(stationary, median, alpha_current).astype(np.uint8, copy=False)


def stabilize_alpha_frames(rgb_frames, alpha_frames, threshold=RGB_STATIC_THRESHOLD):
    """Bounded in-memory worker startup; return mattes and path-free metadata."""
    import numpy as np

    threshold = _threshold(threshold)
    count = len(alpha_frames)
    if not 1 <= count <= MAX_FRAMES or len(rgb_frames) != count:
        raise ValueError("Invalid bounded RGB/person-matte frame count")
    shape = _validate_frame(rgb_frames[0], alpha_frames[0])
    if count * shape[0] * shape[1] * 4 > MAX_SOURCE_BYTES:
        raise ValueError("Prepared RGB/person-matte memory bound exceeded")
    for rgb, alpha in zip(rgb_frames[1:], alpha_frames[1:]):
        _validate_frame(rgb, alpha, shape)
    output, changed = [], 0
    for index in range(count):
        current = alpha_frames[index]
        if index in (0, count - 1):
            fixed = current.copy()
        else:
            fixed = stabilize_frame(*rgb_frames[index - 1:index + 2],
                                    *alpha_frames[index - 1:index + 2], threshold=threshold)
        changed += int(np.count_nonzero(fixed != current))
        output.append(fixed)
    return output, {"applied": count >= 3, "method": METHOD,
                    "rgb_static_threshold": threshold, "frame_count": count,
                    "source_pixels_unchanged": True, "endpoint_mattes_unchanged": True,
                    "changed_alpha_fraction": round(changed / (count * alpha_frames[0].size), 8)}


def _digest(path):
    result = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1048576), b""):
            result.update(chunk)
    return result.hexdigest()


def diagnose_cache(root, threshold=RGB_STATIC_THRESHOLD):
    """Read-only cache QA using at most three RGB/alpha neighbour pairs in RAM.

    No model, socket, source video, private voice/config or worker log is read.
    Expected prepared RGB/alpha digests are checked before and after QA. The
    returned report has enums/counts/metrics/hashes, never paths or image pixels.
    """
    import numpy as np
    from PIL import Image

    threshold = _threshold(threshold)
    cache = Path(root).resolve() / "LiveTalking/data/avatars/teacher_video_v1"
    with (cache / "ready.json").open("rb") as source:
        encoded = source.read(131073)
    if len(encoded) > 131072:
        raise ValueError("Prepared metadata exceeds bound")
    ready = json.loads(encoded)
    if not isinstance(ready, dict):
        raise ValueError("Invalid prepared video metadata")
    count, shape = ready.get("frame_count"), ready.get("size")
    if (ready.get("avatar_id") != "teacher_video_v1" or type(count) is not int
            or not 3 <= count <= MAX_FRAMES or not isinstance(shape, list) or len(shape) != 2
            or any(type(value) is not int or value <= 0 for value in shape)
            or shape[0] * shape[1] > MAX_PIXELS
            or count * shape[0] * shape[1] * 4 > MAX_SOURCE_BYTES):
        raise ValueError("Invalid prepared bounded video metadata")
    expected_names = {f"{index:08d}.png" for index in range(count)}
    for folder, field in (("full_imgs", "frame_sha256"), ("alpha", "alpha_sha256")):
        expected = ready.get(field)
        if (not isinstance(expected, list) or len(expected) != count
                or any(not isinstance(value, str) or len(value) != 64 for value in expected)):
            raise ValueError("Missing bounded prepared cache digests")
        if {path.name for path in (cache / folder).glob("*.png")} != expected_names:
            raise ValueError("Prepared frame names/counts differ")
        for index, expected_hash in enumerate(expected):
            if _digest(cache / folder / f"{index:08d}.png") != expected_hash:
                raise ValueError("Prepared cache integrity mismatch")

    def load(index):
        with Image.open(cache / "full_imgs" / f"{index:08d}.png") as source:
            rgb = np.array(source.convert("RGB"))
        with Image.open(cache / "alpha" / f"{index:08d}.png") as source:
            alpha = np.array(source.convert("L"))
        _validate_frame(rgb, alpha, (shape[1], shape[0]))
        return rgb, alpha

    window = [load(0), load(0), load(1)]
    previous_rgb = previous_matte = previous_fixed = None
    before, after, static_before, static_after, changed = [], [], [], [], 0
    pairs = []
    selected_pairs = {(149, 150), (150, 151), (5, 6), (12, 13)}
    for index in range(count):
        current_rgb, current = window[1]
        fixed = current.copy() if index in (0, count - 1) else stabilize_frame(
            window[0][0], current_rgb, window[2][0],
            window[0][1], current, window[2][1], threshold=threshold)
        changed += int(np.count_nonzero(fixed != current))
        if previous_rgb is not None:
            stationary = np.max(np.maximum(previous_rgb, current_rgb)
                                - np.minimum(previous_rgb, current_rgb), axis=2) <= 8
            flipped = (previous_matte >= 128) != (current >= 128)
            repaired = (previous_fixed >= 128) != (fixed >= 128)
            before.append(float(flipped.mean()))
            after.append(float(repaired.mean()))
            static_before.append(float((flipped & stationary).mean()))
            static_after.append(float((repaired & stationary).mean()))
            if (index - 1, index) in selected_pairs:
                pairs.append({"frames": [index - 1, index], "mask_flip_before": before[-1],
                              "mask_flip_after": after[-1],
                              "rgb_static_flip_before": static_before[-1],
                              "rgb_static_flip_after": static_after[-1]})
        previous_rgb, previous_matte, previous_fixed = current_rgb, current, fixed
        if index < count - 1:
            window = [window[1], window[2], load(min(count - 1, index + 2))]
    # Verify only the cache we read; do not touch the user's original recording.
    for folder, field in (("full_imgs", "frame_sha256"), ("alpha", "alpha_sha256")):
        for index, expected_hash in enumerate(ready[field]):
            if _digest(cache / folder / f"{index:08d}.png") != expected_hash:
                raise ValueError("Prepared cache changed during read-only QA")
    if (cache / "ready.json").read_bytes() != encoded:
        raise ValueError("Prepared metadata changed during read-only QA")
    return {"verified": True, "local_only": True, "dry_run": True, "method": METHOD,
            "rgb_static_threshold": threshold, "frame_count": count, "size": shape,
            "source_sha256": ready.get("source_sha256"), "cache_digests_verified": True,
            "source_cache_unchanged": True, "endpoint_mattes_unchanged": True,
            "changed_alpha_fraction": changed / (count * shape[0] * shape[1]),
            "mask_flip_quantiles_before": np.quantile(before, [.5, .9, .99]).tolist(),
            "mask_flip_quantiles_after": np.quantile(after, [.5, .9, .99]).tolist(),
            "rgb_static_flip_mean_before": float(np.mean(static_before)),
            "rgb_static_flip_mean_after": float(np.mean(static_after)), "selected_pairs": pairs}


def main():
    parser = argparse.ArgumentParser(description="Read-only local matte temporal QA")
    parser.add_argument("--root", type=Path, default=Path("D:/数字人"))
    parser.add_argument("--threshold", type=int, default=RGB_STATIC_THRESHOLD)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    report = diagnose_cache(args.root, args.threshold)
    encoded = json.dumps(report, ensure_ascii=False, indent=2)
    if args.report:
        # A new diagnostic artifact only; never overwrite source/prepared files.
        with args.report.open("x", encoding="utf-8") as output:
            output.write(encoded + "\n")
    print(encoded, flush=True)


if __name__ == "__main__":
    main()
