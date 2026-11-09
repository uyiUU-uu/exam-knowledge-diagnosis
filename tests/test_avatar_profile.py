"""Synthetic avatar metadata, no private photo/model/service accesses."""
import json

import pytest

from local_avatar_runtime.avatar_profile import motion_index, motion_range, read_json, select_profile


def profile(tmp_path, avatar="teacher_photo_v1", voice="windows", count=3):
    directory = tmp_path / "LiveTalking/data/avatars" / avatar
    directory.mkdir(parents=True)
    info = {"avatar_id": avatar, "size": [540, 720], "frame_count": count, "source_fps": 25,
            "status": "ready", "completion_validated": True}
    (directory / "ready.json").write_text(json.dumps(info))
    if avatar == "teacher_video_v1":
        for folder in ("full_imgs", "mask", "alpha"):
            (directory / folder).mkdir()
            for index in range(count):
                (directory / folder / f"{index:08d}.png").write_bytes(b"synthetic-image")
    (tmp_path / "active-avatar.json").write_text(json.dumps({"avatar_id": avatar, "voice": voice}))
    return directory


def test_default_original_profile_is_preserved(tmp_path):
    directory = profile(tmp_path)
    (tmp_path / "active-avatar.json").unlink()
    selected, _, descriptor = select_profile(tmp_path)
    assert selected == directory
    assert descriptor["layout"] == "rgb-video-v1"
    assert descriptor["voice"] == "windows"


def test_dynamic_descriptor_exposes_only_allowlisted_geometry(tmp_path):
    profile(tmp_path, "teacher_video_v1")
    _, _, descriptor = select_profile(tmp_path)
    assert descriptor == {"profile_id": "teacher_video_v1", "voice": "windows",
                          "layout": "rgb-alpha-side-by-side-v1", "width": 540, "height": 720,
                          "frame_count": 3, "source_fps": 25}
    assert "path" not in json.dumps(descriptor)


@pytest.mark.parametrize("value", [
    {"avatar_id": "../../outside", "voice": "windows"},
    {"avatar_id": "teacher_photo_v1", "voice": "cloud"},
    {"avatar_id": "teacher_photo_v1", "voice": "windows", "url": "https://example.org"},
    {"avatar_id": "teacher_photo_v1", "voice": "windows", "version": 2},
])
def test_arbitrary_paths_urls_or_versions_are_rejected(tmp_path, value):
    profile(tmp_path)
    (tmp_path / "active-avatar.json").write_text(json.dumps(value))
    with pytest.raises(ValueError):
        select_profile(tmp_path)


def test_partial_cache_does_not_activate(tmp_path):
    directory = profile(tmp_path, "teacher_video_v1")
    (directory / "alpha/00000001.png").unlink()
    with pytest.raises(ValueError, match="Incomplete"):
        select_profile(tmp_path)


def test_missing_personal_voice_is_not_silently_called_cloned(tmp_path):
    profile(tmp_path, voice="personal-gpt-sovits")
    with pytest.raises(ValueError, match="voice"):
        select_profile(tmp_path)


def test_oversized_or_nondictionary_markers_rejected(tmp_path):
    path = tmp_path / "marker.json"
    path.write_bytes(b" " * 4097)
    with pytest.raises(ValueError):
        read_json(path, 4096)
    path.write_text("[]")
    with pytest.raises(ValueError):
        read_json(path)


def test_continuous_forward_motion_never_reverses_after_loop():
    assert [motion_index(3, 1, i) for i in range(7)] == [1, 2, 0, 1, 2, 0, 1]
    assert motion_index(1, 50, 100) == 0


def test_reviewed_forward_range_preserves_intro_and_neutral_loop():
    assert [motion_index(8, 0, i, 3, 6) for i in range(12)] == [0, 1, 2, 3, 4, 5, 6, 3, 4, 5, 6, 3]
    # Next utterance starts after the last actually delivered frame, including
    # the neutral seam; latent/RGB/alpha all call the same index function.
    assert motion_index(282, 239, 1, 75, 239) == 75
    assert motion_index(282, 75, 164, 75, 239) == 239
    assert motion_index(282, 75, 165, 75, 239) == 75


@pytest.mark.parametrize("start,end", [(True, 2), (0, False), (-1, 2), (2, 1), (0, 3)])
def test_invalid_motion_range_is_rejected(start, end):
    with pytest.raises(ValueError):
        motion_range({"loop_start": start, "loop_end": end}, 3)


@pytest.mark.parametrize("args", [(0, 0, 0), (301, 0, 0), (3, -1, 0), (3, 0, -1), (True, 0, 0)])
def test_invalid_motion_indices(args):
    with pytest.raises(ValueError):
        motion_index(*args)
