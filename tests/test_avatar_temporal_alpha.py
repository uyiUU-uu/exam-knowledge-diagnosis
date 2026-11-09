"""Synthetic CPU-only matte tests: no owner media, voice, GPU or server."""
from pathlib import Path
import json

import pytest

np = pytest.importorskip("numpy")

from local_avatar_runtime.temporal_alpha import (METHOD, diagnose_cache,
                                                stabilize_alpha_frames, stabilize_frame)


def triplet():
    rgb = [np.full((8, 8, 3), 100, np.uint8) for _ in range(3)]
    alpha = [np.zeros((8, 8), np.uint8) for _ in range(3)]
    for item in alpha:
        item[2:6, 3:6] = 255
    return rgb, alpha


def test_removes_one_frame_static_wall_leak_without_mutation():
    rgb, alpha = triplet()
    alpha[1][6:, :2] = 255
    original = [item.copy() for item in [*rgb, *alpha]]
    fixed, info = stabilize_alpha_frames(rgb, alpha)
    assert fixed[1][6:, :2].max() == 0
    assert fixed[1][2:6, 3:6].min() == 255
    assert info == {"applied": True, "method": METHOD, "rgb_static_threshold": 12,
                    "frame_count": 3, "source_pixels_unchanged": True,
                    "endpoint_mattes_unchanged": True, "changed_alpha_fraction": round(4 / 192, 8)}
    for before, after in zip(original, [*rgb, *alpha]):
        np.testing.assert_array_equal(before, after)


def test_fills_one_frame_static_shirt_hole():
    rgb, alpha = triplet()
    alpha[1][3, 4] = 0
    fixed = stabilize_frame(*rgb, *alpha)
    assert fixed[3, 4] == 255


def test_genuine_moving_hand_keeps_current_own_matte():
    rgb, alpha = triplet()
    # The hand exists only now; the RGB motion must prevent median erasure.
    alpha[1][4, 1] = 255
    rgb[1][4, 1] = [205, 155, 120]
    fixed, _ = stabilize_alpha_frames(rgb, alpha)
    assert fixed[1][4, 1] == 255


def test_both_rgb_neighbours_must_be_static():
    rgb, alpha = triplet()
    alpha[1][6, 1] = 255
    rgb[2][6, 1, 0] = 113
    fixed = stabilize_frame(*rgb, *alpha)
    assert fixed[6, 1] == 255


def test_rgb_threshold_is_inclusive_without_uint8_wraparound():
    rgb, alpha = triplet()
    alpha[1][6, 1] = 255
    rgb[0][6, 1] = 112
    rgb[2][6, 1] = 88
    assert stabilize_frame(*rgb, *alpha)[6, 1] == 0
    rgb[0][6, 1] = 113
    assert stabilize_frame(*rgb, *alpha)[6, 1] == 255
    rgb[0][6, 1] = 0
    rgb[1][6, 1] = 255
    rgb[2][6, 1] = 0
    assert stabilize_frame(*rgb, *alpha)[6, 1] == 255


def test_soft_edge_median_preserves_dtype_and_face_guard():
    rgb, alpha = triplet()
    alpha[0][6, 1], alpha[1][6, 1], alpha[2][6, 1] = 64, 192, 96
    fixed = stabilize_frame(*rgb, *alpha)
    assert fixed.dtype == np.uint8
    assert fixed[6, 1] == 96
    assert fixed[2:6, 3:6].min() == 255


def test_endpoints_and_loop_seam_are_not_wrapped_or_smeared():
    rgb, alpha = triplet()
    alpha[0][:2, :2] = 255
    alpha[-1][6:, 6:] = 255
    fixed, _ = stabilize_alpha_frames(rgb, alpha)
    np.testing.assert_array_equal(fixed[0], alpha[0])
    np.testing.assert_array_equal(fixed[-1], alpha[-1])
    assert fixed[0] is not alpha[0]
    assert fixed[-1] is not alpha[-1]


def test_small_profile_passthrough_is_a_copy_not_alias():
    rgb, alpha = triplet()
    for count in (1, 2):
        fixed, info = stabilize_alpha_frames(rgb[:count], alpha[:count])
        assert not info["applied"]
        for current, original in zip(fixed, alpha[:count]):
            np.testing.assert_array_equal(current, original)
            assert current is not original


@pytest.mark.parametrize("threshold", [-1, 17, True, 12.0, "12"])
def test_bad_threshold_rejected(threshold):
    rgb, alpha = triplet()
    with pytest.raises(ValueError, match="threshold"):
        stabilize_frame(*rgb, *alpha, threshold=threshold)


@pytest.mark.parametrize("change", ["count", "rgb_dtype", "alpha_dtype", "geometry", "empty", "oversized"])
def test_unbounded_or_mismatched_inputs_rejected(change):
    rgb, alpha = triplet()
    if change == "count":
        rgb = rgb[:2]
    elif change == "rgb_dtype":
        rgb[1] = rgb[1].astype(np.float32)
    elif change == "alpha_dtype":
        alpha[1] = alpha[1].astype(np.float32)
    elif change == "geometry":
        alpha[1] = alpha[1][:4]
    elif change == "empty":
        rgb, alpha = [], []
    elif change == "oversized":
        rgb *= 101
        alpha *= 101
    with pytest.raises(ValueError):
        stabilize_alpha_frames(rgb, alpha)


def synthetic_cache(tmp_path):
    import hashlib
    from PIL import Image

    cache = tmp_path / "LiveTalking/data/avatars/teacher_video_v1"
    rgb, alpha = triplet()
    alpha[1][6:, :2] = 255
    hashes = {}
    for folder, arrays in (("full_imgs", rgb), ("alpha", alpha)):
        (cache / folder).mkdir(parents=True)
        hashes[folder] = []
        for index, pixels in enumerate(arrays):
            path = cache / folder / f"{index:08d}.png"
            Image.fromarray(pixels).save(path)
            hashes[folder].append(hashlib.sha256(path.read_bytes()).hexdigest())
    ready = {"avatar_id": "teacher_video_v1", "frame_count": 3, "size": [8, 8],
             "frame_sha256": hashes["full_imgs"], "alpha_sha256": hashes["alpha"],
             "source_sha256": "a" * 64}
    (cache / "ready.json").write_text(json.dumps(ready), encoding="utf-8")
    return cache


def test_readonly_cache_qa_preserves_hashes_and_reduces_static_flashing(tmp_path):
    cache = synthetic_cache(tmp_path)
    before = {path: path.read_bytes() for path in cache.rglob("*") if path.is_file()}
    report = diagnose_cache(tmp_path)
    assert report["cache_digests_verified"] and report["source_cache_unchanged"]
    assert report["rgb_static_flip_mean_after"] < report["rgb_static_flip_mean_before"]
    assert report["source_sha256"] == "a" * 64
    assert "path" not in json.dumps(report)
    assert before == {path: path.read_bytes() for path in cache.rglob("*") if path.is_file()}


def test_readonly_cache_qa_refuses_tampered_matte(tmp_path):
    cache = synthetic_cache(tmp_path)
    (cache / "alpha/00000001.png").write_bytes(b"tampered")
    with pytest.raises(ValueError, match="integrity"):
        diagnose_cache(tmp_path)


def test_memory_bound_is_checked_without_allocating_a_whole_video():
    rgb = np.zeros((1024, 1024, 3), np.uint8)
    alpha = np.zeros((1024, 1024), np.uint8)
    with pytest.raises(ValueError, match="memory bound"):
        stabilize_alpha_frames([rgb] * 300, [alpha] * 300)


def test_readonly_cache_qa_rejects_nonobject_metadata(tmp_path):
    cache = synthetic_cache(tmp_path)
    (cache / "ready.json").write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="metadata"):
        diagnose_cache(tmp_path)


def test_worker_applies_once_before_ready_without_runtime_cache_writes():
    source = (Path(__file__).resolve().parents[1] / "local_avatar_runtime/server.py").read_text(encoding="utf-8")
    assert source.count("stabilize_alpha_frames(avatar[0], alpha_frames)") == 1
    assert source.index("stabilize_alpha_frames(avatar[0], alpha_frames)") < source.index("personal_voice.prepare()")
    assert '"alpha_stabilization": alpha_stabilization' in source
    assert "alpha_frames =" in source
