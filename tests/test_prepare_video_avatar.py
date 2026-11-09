"""Pure bounded preparation contract tests; no owner media/models are accessed."""
from pathlib import Path
import importlib.util

import pytest

MODULE = Path(__file__).resolve().parents[1] / "local_avatar_runtime/prepare_video_avatar.py"
spec = importlib.util.spec_from_file_location("prepare_video_avatar", MODULE)
video = importlib.util.module_from_spec(spec)
spec.loader.exec_module(video)


def test_forward_25fps_source_sampling_is_bounded():
    indices = video.source_frame_indices(338, 30)
    assert len(indices) == 282
    assert indices[:10] == [0, 1, 2, 4, 5, 6, 7, 8, 10, 11]
    assert indices[-1] == 337
    assert indices == sorted(indices)
    assert len(set(indices)) == len(indices)


@pytest.mark.parametrize("count,fps", [(0, 30), (5001, 30), (10, 0), (10, 121)])
def test_sampling_rejects_unbounded_bad_source(count, fps):
    with pytest.raises(ValueError):
        video.source_frame_indices(count, fps)


def test_crop_preserves_aspect_and_original_bounds():
    assert video.validate_crop(video.SOURCE_CROP, (720, 1280)) == [105, 365, 585, 1005]
    with pytest.raises(ValueError):
        video.validate_crop((0, 0, 720, 1280), (720, 1280))
    with pytest.raises(ValueError):
        video.validate_crop((-1, 0, 539, 720), (720, 1280))


def test_face_selection_avoids_smaller_hand_false_detection():
    assert video.select_face([(420, 707, 84, 84), (288, 460, 124, 124)]) == [288, 460, 412, 584]
    assert video.select_face([(1, 700, 120, 120), (294, 475, 122, 122)], [288, 460, 412, 584]) == [294, 475, 416, 597]
    assert video.select_face([(1, 700, 120, 120)], [288, 460, 412, 584]) is None


def test_face_gaps_only_internal_short_actual_endpoints():
    boxes, count = video.interpolate_face_boxes([[10, 10, 50, 50], None, [20, 20, 60, 60]])
    assert boxes == [[10, 10, 50, 50], [15, 15, 55, 55], [20, 20, 60, 60]]
    assert count == 1
    for source in ([None, [10, 10, 50, 50]], [[10, 10, 50, 50], None],
                   [[10, 10, 50, 50], *([None] * 6), [20, 20, 60, 60]]):
        with pytest.raises(RuntimeError):
            video.interpolate_face_boxes(source)


def test_video_cache_is_separate_from_photo(tmp_path):
    path = video.cache_directory(tmp_path)
    assert path == tmp_path / "LiveTalking/data/avatars/teacher_video_v1"
    assert path.name != "teacher_photo_v1"


def test_manifest_is_atomic_with_separate_temporary(tmp_path):
    output = tmp_path / "ready.json"
    video.write_json(output, {"status": "ready", "local_only": True})
    assert '"local_only": true' in output.read_text(encoding="utf-8")
    assert not output.with_suffix(".json.new").exists()


def test_source_restricts_network_and_completion_lifecycle():
    source = MODULE.read_text(encoding="utf-8")
    assert 'weights=None, weights_backbone=None' in source
    assert 'map_location="cpu", weights_only=True' in source
    assert 'write_json(cache / "ready.json", ready)' in source
    assert 'write_json(cache / "cpu_prepared.json", manifest)' in source
    assert '"local_only": True' in source
    assert 'torch.load' in source
    assert 'requests.' not in source
    assert 'urlopen' not in source


def test_semantic_edge_bound_removes_wall_without_cutting_shirt():
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    alpha = np.zeros((720, 540), np.uint8)
    alpha[50:, 180:360] = 255
    alpha[480:600, 140:180] = 255
    probability = np.zeros((720, 540), np.float32)
    probability[50:, 180:360] = .99
    probability[350:, 240:300] = .01
    refined = video.refine_alpha_bounds(alpha, probability, [200, 80, 340, 230], cv2, np)
    assert refined[500, 150] == 0
    assert refined[500, 270] == 255
    assert refined[180, 270] == 255


def test_semantic_edge_bound_refuses_to_clip_real_mouth():
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    alpha = np.zeros((720, 540), np.uint8)
    alpha[50:, 180:360] = 255
    alpha[160:190, 235:305] = 0
    probability = np.zeros((720, 540), np.float32)
    probability[50:, 180:360] = .99
    with pytest.raises(RuntimeError, match="mouth"):
        video.refine_alpha_bounds(alpha, probability, [200, 80, 340, 230], cv2, np)
