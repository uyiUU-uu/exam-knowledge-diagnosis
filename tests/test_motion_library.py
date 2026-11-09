"""Synthetic recordings only: no owner videos, references, GPU or models."""
import hashlib
import json
import pickle
import struct
import zipfile
import zlib

import pytest

from local_avatar_runtime import motion_library as motion
from local_avatar_runtime import import_motion_library as importer


def _chunk(kind, value):
    return struct.pack(">I", len(value)) + kind + value + struct.pack(">I", zlib.crc32(kind + value) & 0xffffffff)


def _png(width, height, *, gray=False, value=127):
    channels = 1 if gray else 3
    rows = (b"\0" + bytes([value]) * width * channels) * height
    header = struct.pack(">IIBBBBB", width, height, 8, 0 if gray else 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", header) + _chunk(b"IDAT", zlib.compress(rows)) + _chunk(b"IEND", b"")


def _hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepared_cache(directory, count=3):
    torch = pytest.importorskip("torch")
    directory.mkdir(parents=True)
    size, faces, masks = [240, 320], [[80, 40, 140, 130]] * count, [[60, 20, 160, 150]] * count
    hashes = {}
    for folder, field, gray, geometry in (
            ("full_imgs", "frame_sha256", False, size),
            ("alpha", "alpha_sha256", True, size),
            ("mask", "jaw_sha256", True, [100, 130])):
        (directory / folder).mkdir()
        values = []
        for index in range(count):
            path = directory / folder / f"{index:08d}.png"
            path.write_bytes(_png(*geometry, gray=gray, value=index + 20))
            values.append(_hash(path))
        hashes[field] = values
    (directory / "coords.pkl").write_bytes(pickle.dumps(faces))
    (directory / "mask_coords.pkl").write_bytes(pickle.dumps(masks))
    torch.save([torch.full((1, 8, 32, 32), float(index), dtype=torch.float16) for index in range(count)],
               directory / "latents.pt")
    info = {"avatar_id": "teacher_video_v1", "status": "ready", "completion_validated": True,
            "local_only": True, "size": size, "source_fps": 25, "frame_count": count,
            "face_boxes": faces, "neutral_frame": 0, "latents_sha256": _hash(directory / "latents.pt"),
            "source": "PRIVATE_SOURCE_DO_NOT_COPY", **hashes}
    (directory / "ready.json").write_text(json.dumps(info), encoding="utf-8")
    return directory


@pytest.fixture
def profile_cache(tmp_path):
    return prepared_cache(tmp_path / "LiveTalking/data/avatars/teacher_video_v1")


def _register(root, cue="explain", *, asset_id="profile", start=0, end=2):
    return importer.register_motion(root, cue, asset_id=asset_id, start=start, end=end,
                                    reviewed_neutral_endpoints=True)


def test_absent_and_explicit_empty_library_do_not_invent_gestures(tmp_path):
    library = motion.load_motion_manifest(tmp_path, "teacher_video_v1")
    assert library["available"] == []
    assert library["generation"] == "reviewed_recordings_only"
    assert library.public_descriptor()["fallback"] == "stable-pose"
    assert not (tmp_path / "motion-library").exists()
    importer.initialize_library(tmp_path)
    assert json.loads((tmp_path / "motion-library/manifest.json").read_text())["actions"] == []
    assert motion.load_motion_manifest(tmp_path, "teacher_video_v1")["available"] == []
    for cue in motion.CUES:
        plan = motion.plan_motion(cue, library, neutral_frame=75)
        assert plan["recorded"] is False
        assert plan["mode"] == "stable_body"
        assert [motion.motion_frame_index(plan, n) for n in (0, 1, 281, 2000)] == [75] * 4


def test_annotation_preserves_source_and_public_descriptor_has_no_paths(tmp_path, profile_cache):
    before = {str(path.relative_to(profile_cache)): _hash(path) for path in profile_cache.rglob("*") if path.is_file()}
    library = _register(tmp_path)
    assert library["available"] == ["explain"]
    public = json.dumps(library.public_descriptor())
    assert str(tmp_path) not in public
    assert "PRIVATE_SOURCE" not in public
    assert "source" not in library["actions"]["explain"]
    assert before == {str(path.relative_to(profile_cache)): _hash(path) for path in profile_cache.rglob("*") if path.is_file()}
    assert motion.load_motion_manifest(tmp_path, "teacher_photo_v1")["available"] == []


def test_recorded_motion_advances_once_then_holds_without_reverse_or_loop(tmp_path, profile_cache):
    library = _register(tmp_path, start=1, end=2)
    plan = motion.plan_motion("explain", library, neutral_frame=0)
    assert plan == {"cue": "explain", "mode": "recorded_once_then_hold", "asset_id": "profile",
                    "frame_start": 1, "frame_end": 2, "hold_frame": 2, "recorded": True}
    assert [motion.motion_frame_index(plan, n) for n in range(9)] == [1, 2, 2, 2, 2, 2, 2, 2, 2]
    assert motion.plan_motion("explain", library) == motion.plan_motion("explain", library)
    assert motion.plan_motion("compare", library)["mode"] == "stable_body"


@pytest.mark.parametrize("cue", ["../../clip", "https://example.test/clip", "dance", True, None])
def test_invalid_cues_are_rejected(cue):
    with pytest.raises(ValueError):
        motion.plan_motion(cue)


def test_names_alone_cannot_claim_a_prepared_motion():
    with pytest.raises(ValueError, match="descriptors"):
        motion.plan_motion("explain", ["explain"])
    with pytest.raises(ValueError, match="reviewed"):
        motion.plan_motion("explain", {"explain": {"cue": "explain", "asset_id": "profile"}})


@pytest.mark.parametrize("start,end", [(True, 2), (0, False), (-1, 2), (2, 1), (0, 3)])
def test_registration_requires_bounded_real_frame_interval(tmp_path, profile_cache, start, end):
    with pytest.raises(ValueError):
        _register(tmp_path, start=start, end=end)
    assert not (tmp_path / "motion-library/manifest.json").exists()


def test_registration_requires_review_and_rejects_implicit_overwrite(tmp_path, profile_cache):
    with pytest.raises(ValueError, match="review"):
        importer.register_motion(tmp_path, "explain", start=0, end=2)
    _register(tmp_path)
    before = (tmp_path / "motion-library/manifest.json").read_bytes()
    with pytest.raises(ValueError, match="already"):
        _register(tmp_path)
    assert (tmp_path / "motion-library/manifest.json").read_bytes() == before


@pytest.mark.parametrize("extra", [{"path": "C:/private"}, {"url": "https://example.test"}, {"version": 2}, {"actions": [None]}])
def test_manifest_rejects_unknown_fields_urls_and_versions(tmp_path, extra):
    directory = tmp_path / "motion-library"
    directory.mkdir()
    (directory / "manifest.json").write_text(json.dumps({"version": 1, "profile_id": "teacher_video_v1", "actions": [], **extra}))
    with pytest.raises(ValueError):
        motion.load_motion_manifest(tmp_path, "teacher_video_v1")


@pytest.mark.parametrize("asset_id", ["../outside", "C:/private", "https://example.test", "\\\\server\\clip", "a/b", "a\\b", ""])
def test_asset_ids_never_resolve_paths_or_urls(tmp_path, asset_id):
    with pytest.raises(ValueError):
        motion.resolve_cache_directory(tmp_path, "teacher_video_v1", asset_id)


def test_changed_recording_or_ready_metadata_invalidates_registration(tmp_path, profile_cache):
    _register(tmp_path)
    path = profile_cache / "full_imgs/00000001.png"
    path.write_bytes(_png(240, 320, value=99))
    with pytest.raises(ValueError, match="digest"):
        motion.load_motion_manifest(tmp_path, "teacher_video_v1")


@pytest.mark.parametrize("field,value", [("frame_count", 301), ("frame_count", True), ("source_fps", 30),
                                         ("completion_validated", False), ("local_only", False)])
def test_incomplete_or_unbounded_cache_is_never_registered(tmp_path, profile_cache, field, value):
    ready = profile_cache / "ready.json"
    info = json.loads(ready.read_text())
    info[field] = value
    ready.write_text(json.dumps(info))
    with pytest.raises(ValueError):
        _register(tmp_path)


def test_missing_or_extra_frame_is_rejected(tmp_path, profile_cache):
    (profile_cache / "alpha/extra.png").write_bytes(_png(240, 320, gray=True))
    with pytest.raises(ValueError, match="frame set"):
        motion.inspect_prepared_cache(profile_cache)


def test_png_with_valid_crc_but_invalid_compressed_pixels_is_not_registered(tmp_path, profile_cache):
    path = profile_cache / "full_imgs/00000001.png"
    original = path.read_bytes()
    path.write_bytes(original[:33] + _chunk(b"IDAT", b"invalid-zlib-pixels") + _chunk(b"IEND", b""))
    ready = profile_cache / "ready.json"
    info = json.loads(ready.read_text())
    info["frame_sha256"][1] = _hash(path)
    ready.write_text(json.dumps(info))
    with pytest.raises(ValueError, match="PNG integrity"):
        _register(tmp_path)
    assert not (tmp_path / "motion-library").exists()


def test_executable_coordinate_pickle_is_blocked_before_execution(tmp_path):
    sentinel = tmp_path / "executed.txt"

    class Unsafe:
        def __reduce__(self):
            return (eval, (f"open({str(sentinel)!r}, 'w').write('unsafe')",))

    path = tmp_path / "coords.pkl"
    path.write_bytes(pickle.dumps(Unsafe()))
    with pytest.raises(ValueError, match="Executable"):
        motion.read_coordinate_cache(path, 2, 240, 320)
    assert not sentinel.exists()


def test_pickle_extension_cache_cannot_bypass_primitive_restriction(tmp_path):
    path = tmp_path / "coords.pkl"
    path.write_bytes(b"\x80\x02\x82\x01.")  # protocol 2, EXT1, extension code 1, STOP
    with pytest.raises(ValueError, match="forbidden"):
        motion.read_coordinate_cache(path, 2, 240, 320)


def test_latent_compression_bomb_is_rejected_without_torch_loading(tmp_path, monkeypatch):
    path = tmp_path / "latents.pt"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("data/0", b"\0" * 1048576)
    torch = pytest.importorskip("torch")
    monkeypatch.setattr(torch, "load", lambda *args, **kwargs: pytest.fail("unsafe archive reached torch.load"))
    with pytest.raises(ValueError, match="CPU validation"):
        motion.read_latent_cache(path, 2)


def test_import_copies_only_ready_assets_and_sanitizes_private_metadata(tmp_path, profile_cache):
    source = prepared_cache(tmp_path / "independent-cache")
    (source / "private-reference.wav").write_bytes(b"DO_NOT_READ_OR_COPY")
    before = {str(path.relative_to(source)): _hash(path) for path in source.rglob("*") if path.is_file()}
    library = importer.import_motion_cache(tmp_path, source, "question", asset_id="question_take1", start=0, end=2,
                                           reviewed_neutral_endpoints=True)
    target = tmp_path / "motion-library/assets/question_take1"
    assert library["available"] == ["question"]
    assert target.is_dir()
    assert not (target / "private-reference.wav").exists()
    assert "PRIVATE_SOURCE" not in (target / "ready.json").read_text()
    assert before == {str(path.relative_to(source)): _hash(path) for path in source.rglob("*") if path.is_file()}
    assert motion.resolve_cache_directory(tmp_path, "teacher_video_v1", "question_take1") == target
    _register(tmp_path, "summary", asset_id="question_take1", start=1, end=2)
    assert motion.load_motion_manifest(tmp_path, "teacher_video_v1")["available"] == ["question", "summary"]


def test_import_requires_exact_prepared_source_and_never_overwrites(tmp_path, profile_cache):
    raw = tmp_path / "raw-input"
    raw.mkdir()
    with pytest.raises(ValueError):
        importer.import_motion_cache(tmp_path, raw, "question", asset_id="question_take1", start=0, end=2,
                                     reviewed_neutral_endpoints=True)
    assert not (tmp_path / "motion-library").exists()
    source = prepared_cache(tmp_path / "source-cache")
    importer.import_motion_cache(tmp_path, source, "question", asset_id="question_take1", start=0, end=2,
                                 reviewed_neutral_endpoints=True)
    with pytest.raises(ValueError, match="already exists"):
        importer.import_motion_cache(tmp_path, source, "summary", asset_id="question_take1", start=0, end=2,
                                     reviewed_neutral_endpoints=True)


def test_symlink_source_and_registry_are_rejected(tmp_path, profile_cache):
    link = tmp_path / "linked-source"
    try:
        link.symlink_to(profile_cache, target_is_directory=True)
    except OSError:
        pytest.skip("Windows symlink creation is unavailable for this account")
    with pytest.raises(ValueError, match="links"):
        motion.inspect_prepared_cache(link)
    (tmp_path / "motion-library").symlink_to(tmp_path / "linked-source", target_is_directory=True)
    with pytest.raises(ValueError, match="links"):
        motion.load_motion_manifest(tmp_path, "teacher_video_v1")


def test_loader_returns_matching_six_parts_on_cpu_and_no_unregistered_cache(tmp_path, profile_cache, monkeypatch):
    torch = pytest.importorskip("torch")
    pytest.importorskip("cv2")
    library = _register(tmp_path)
    original = torch.load
    calls = []

    def safe_load(*args, **kwargs):
        calls.append(kwargs)
        return original(*args, **kwargs)

    monkeypatch.setattr(torch, "load", safe_load)
    rgb, masks, coords, mask_coords, latents, alpha = motion.load_motion_cache(library, "profile")
    assert all(len(part) == 3 for part in (rgb, masks, coords, mask_coords, latents, alpha))
    assert rgb[1].shape == (320, 240, 3)
    assert masks[1].shape == (130, 100, 3)
    assert alpha[1].shape == (320, 240)
    assert int(rgb[1][0, 0, 0]) == int(alpha[1][0, 0]) == 21
    assert float(latents[1][0, 0, 0, 0]) == 1
    assert all(value.device.type == "cpu" for value in latents)
    assert calls and all(item == {"map_location": "cpu", "weights_only": True} for item in calls)
    with pytest.raises(ValueError, match="not registered"):
        motion.load_motion_cache(library, "never_imported")
    with pytest.raises(ValueError, match="validated"):
        motion.load_motion_cache(library.public_descriptor(), "profile")


def test_cli_init_outputs_available_empty_without_any_source_access(tmp_path, capsys):
    assert importer.main(["--root", str(tmp_path), "init"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["available"] == []
    assert output["fallback"] == "stable-pose"
    assert str(tmp_path) not in json.dumps(output)


def test_cli_does_not_accept_urls_as_source(tmp_path, capsys):
    with pytest.raises(SystemExit) as error:
        importer.main(["--root", str(tmp_path), "import-cache", "--source-prepared-cache", "https://example.test",
                       "--asset-id", "question_take1", "--cue", "question", "--start", "0", "--end", "2",
                       "--reviewed-neutral-endpoints"])
    assert error.value.code == 2
    output = capsys.readouterr().err
    assert str(tmp_path) not in output
    assert "example.test" not in output


def test_resource_bounds_reject_before_copy_or_gpu_use(tmp_path, profile_cache, monkeypatch):
    source = prepared_cache(tmp_path / "another-cache")
    monkeypatch.setattr(importer, "MAX_LIBRARY_BYTES", 1)
    with pytest.raises(ValueError, match="storage bound"):
        importer.import_motion_cache(tmp_path, source, "question", asset_id="question_take1", start=0, end=2,
                                     reviewed_neutral_endpoints=True)
    assert not (tmp_path / "motion-library").exists()


def test_copy_rejects_oversized_regular_files_before_creating_target(tmp_path, monkeypatch):
    source, target = tmp_path / "small.png", tmp_path / "copy.png"
    source.write_bytes(b"123456")
    monkeypatch.setattr(importer, "MAX_FILE_BYTES", 4)
    with pytest.raises(ValueError, match="bounded"):
        importer._copy_regular(source, target)
    assert not target.exists()
