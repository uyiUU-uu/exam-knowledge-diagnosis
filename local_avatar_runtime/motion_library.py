"""Bounded, local, reviewed recordings for semantic body-motion cues.

The manifest contains IDs and frame ranges, never user-supplied paths. A cue
does not create a gesture: only a reviewed prepared recording is available.
Missing cues freeze the real neutral body frame while mouth inference may run.
This module never imports a GPU model or loads all library assets into memory.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import pickle
import pickletools
import re
import stat
import struct
import zipfile
from pathlib import Path

CUES = ("neutral", "explain", "question", "enumerate", "emphasize", "point_left",
        "compare", "summary", "listen")
PROFILE_IDS = {"teacher_photo_v1", "teacher_video_v1"}
MANIFEST_VERSION = 1
MAX_FRAMES = 300
MAX_MANIFEST_BYTES = 32768
MAX_READY_BYTES = 131072
MAX_FILE_BYTES = 16 * 1024 * 1024
MAX_LATENT_BYTES = 16 * 1024 * 1024
MAX_CACHE_BYTES = 600 * 1024 * 1024
MAX_LIBRARY_BYTES = 2 * 1024 * 1024 * 1024
MAX_DECODED_BYTES = 600 * 1024 * 1024
_ASSET_ID = re.compile(r"[a-z][a-z0-9_-]{0,47}\Z")
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_ACTION_KEYS = {"cue", "asset_id", "frame_start", "frame_end", "neutral_start",
                "neutral_end", "reviewed", "ready_sha256"}
_COORDINATE_OPCODES = {"INT", "BININT", "BININT1", "BININT2", "LONG", "LONG1", "LONG4",
    "MARK", "LIST", "EMPTY_LIST", "APPEND", "APPENDS", "TUPLE", "EMPTY_TUPLE",
    "TUPLE1", "TUPLE2", "TUPLE3", "PUT", "BINPUT", "LONG_BINPUT", "GET", "BINGET",
    "LONG_BINGET", "MEMOIZE", "PROTO", "FRAME", "STOP"}


def _integer(value, minimum, maximum, label):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"Invalid bounded {label}")
    return value


def _has_link(path):
    if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
        return True
    try:
        return bool(getattr(path.lstat(), "st_file_attributes", 0) & 0x400)
    except FileNotFoundError:
        return False


def reject_links(path):
    """Reject symlinks/junctions before resolve() can hide an escaped path."""
    for candidate in (path, *path.parents):
        if _has_link(candidate):
            raise ValueError("Symbolic links and junctions are not allowed")


def local_directory(value):
    text = str(value)
    if "://" in text or text.startswith(("\\\\", "//")):
        raise ValueError("Only an explicit local directory is allowed")
    path = Path(value).absolute()
    reject_links(path)
    if not path.is_dir():
        raise ValueError("Local directory does not exist")
    return path.resolve()


def registry_directory(root):
    root = local_directory(root)
    directory = root / "motion-library"
    reject_links(directory)
    if directory.exists() and not directory.is_dir():
        raise ValueError("Invalid local motion registry")
    return directory


def _regular_file(path, bound):
    reject_links(path)
    try:
        result = path.stat()
    except OSError as error:
        raise ValueError("Prepared cache file is missing") from error
    if not stat.S_ISREG(result.st_mode) or not 0 < result.st_size <= bound:
        raise ValueError("Invalid or oversized prepared cache file")
    return result.st_size


def _read_json(path, bound):
    _regular_file(path, bound)
    with path.open("rb") as source:
        data = source.read(bound + 1)
    if len(data) > bound:
        raise ValueError("Local metadata exceeds its size bound")
    try:
        result = json.loads(data)
    except (ValueError, UnicodeError) as error:
        raise ValueError("Invalid local metadata") from error
    if not isinstance(result, dict):
        raise ValueError("Local metadata must be an object")
    return result


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def validate_asset_id(value):
    if type(value) is not str or not _ASSET_ID.fullmatch(value):
        raise ValueError("Invalid local motion asset ID")
    return value


def _profile_id(profile):
    value = profile.get("profile_id") if isinstance(profile, dict) else profile
    if type(value) is not str or value not in PROFILE_IDS:
        raise ValueError("Unknown local motion profile")
    return value


def resolve_cache_directory(root, profile, asset_id):
    """Server-only ID resolution. Never put its returned Path in an API response."""
    root = local_directory(root)
    profile_id = _profile_id(profile)
    asset_id = validate_asset_id(asset_id)
    directory = (root / "LiveTalking/data/avatars" / profile_id if asset_id == "profile"
                 else registry_directory(root) / "assets" / asset_id)
    reject_links(directory)
    if not directory.is_dir():
        raise ValueError("Registered prepared motion cache is missing")
    return directory


class _PrimitiveUnpickler(pickle.Unpickler):
    def find_class(self, module, name):
        raise ValueError("Executable pickle content is forbidden")

    def persistent_load(self, pid):
        raise ValueError("Persistent pickle references are forbidden")


def read_coordinate_cache(path, count, width, height):
    """Read upstream primitive coordinates without permitting pickle globals."""
    _regular_file(path, 65536)
    try:
        with path.open("rb") as source:
            data = source.read(65537)
        if len(data) > 65536:
            raise ValueError("Coordinate cache exceeds its size bound")
        # EXT opcodes can consult the process-wide extension cache without a
        # find_class call. Permit only integer/list/tuple/memo primitives.
        try:
            for opcode, _argument, _position in pickletools.genops(data):
                if opcode.name not in _COORDINATE_OPCODES:
                    raise ValueError("Executable pickle content is forbidden")
        except ValueError as error:
            raise ValueError("Executable or malformed coordinate pickle is forbidden") from error
        stream = io.BytesIO(data)
        value = _PrimitiveUnpickler(stream).load()
        if stream.read(1):
            raise ValueError("Trailing coordinate-cache content")
    except (pickle.PickleError, EOFError, TypeError, OverflowError, RecursionError) as error:
        raise ValueError("Invalid primitive coordinate cache") from error
    return _boxes(value, count, width, height)


def _boxes(value, count, width, height):
    if type(value) is not list or len(value) != count:
        raise ValueError("Prepared coordinate count mismatch")
    result = []
    for box in value:
        if type(box) not in (list, tuple) or len(box) != 4 or any(type(n) is not int for n in box):
            raise ValueError("Invalid prepared coordinates")
        left, top, right, bottom = box
        if not 0 <= left < right <= width or not 0 <= top < bottom <= height:
            raise ValueError("Prepared coordinates exceed geometry")
        result.append(list(box))
    return result


def _png_header(path, expected_size, gray):
    _regular_file(path, MAX_FILE_BYTES)
    with path.open("rb") as source:
        header = source.read(33)
    if len(header) != 33 or header[:8] != _PNG_SIGNATURE or header[8:16] != b"\x00\x00\x00\x0dIHDR":
        raise ValueError("Invalid prepared PNG header")
    width, height, depth, color, compression, filtering, interlace = struct.unpack(
        ">IIBBBBB", header[16:29])
    if ((width, height) != expected_size or depth != 8 or color != (0 if gray else 2)
            or compression != 0 or filtering != 0 or interlace not in (0, 1)):
        raise ValueError("Prepared PNG geometry or channels mismatch")


def _verify_png(path):
    # Verification is one image at a time, entirely on CPU; no retained frames.
    try:
        from PIL import Image
        with Image.open(path) as image:
            image.verify()
        # verify() checks structure/CRC, but malformed IDAT can still be found
        # only by decoding. The header geometry was already bounded above.
        with Image.open(path) as image:
            image.load()
    except Exception as error:
        raise ValueError("Prepared PNG integrity check failed") from error


def inspect_prepared_cache(directory, *, profile=None, deep=False):
    """Validate only ready-cache assets, never the source video/ref/audio.

    Every invocation verifies bounded files and digests. Import/registration use
    deep=True to check PNG integrity and weights-only CPU latent tensor shapes.
    Returning metadata does not keep decoded RGB or latent assets resident.
    """
    directory = local_directory(directory)
    info = _read_json(directory / "ready.json", MAX_READY_BYTES)
    size = info.get("size")
    if (type(size) is not list or len(size) != 2
            or any(type(n) is not int for n in size)
            or not 240 <= size[0] <= 720 or not 320 <= size[1] <= 960
            or size[0] % 2 or size[1] % 2):
        raise ValueError("Invalid prepared motion geometry")
    width, height = size
    count = _integer(info.get("frame_count"), 2, MAX_FRAMES, "motion frame count")
    if (info.get("status") != "ready" or info.get("completion_validated") is not True
            or type(info.get("source_fps")) is not int or info["source_fps"] != 25
            or info.get("local_only") is not True
            or info.get("avatar_id") != "teacher_video_v1"):
        raise ValueError("Source is not a completed local prepared video cache")
    if isinstance(profile, dict) and (profile.get("width"), profile.get("height")) != (width, height):
        raise ValueError("Motion cache and selected avatar geometry disagree")
    neutral = _integer(info.get("neutral_frame", 0), 0, count - 1, "neutral frame")
    boxes = read_coordinate_cache(directory / "coords.pkl", count, width, height)
    mask_boxes = read_coordinate_cache(directory / "mask_coords.pkl", count, width, height)
    if boxes != _boxes(info.get("face_boxes"), count, width, height):
        raise ValueError("Prepared face metadata and coordinate cache disagree")
    for face, mask in zip(boxes, mask_boxes):
        if not (mask[0] <= face[0] < face[2] <= mask[2] and mask[1] <= face[1] < face[3] <= mask[3]):
            raise ValueError("Prepared jaw mask must contain the actual face")
    disk_bytes = sum(_regular_file(directory / name, bound) for name, bound in (
        ("ready.json", MAX_READY_BYTES), ("coords.pkl", 65536), ("mask_coords.pkl", 65536),
        ("latents.pt", MAX_LATENT_BYTES)))
    # Account for upstream BGR masks, RGB, alpha and float32 CPU latent upper bound.
    decoded = count * (width * height * 4 + 8 * 32 * 32 * 4)
    decoded += sum((b[2] - b[0]) * (b[3] - b[1]) * 3 for b in mask_boxes)
    if decoded > MAX_DECODED_BYTES:
        raise ValueError("Prepared motion exceeds the decoded CPU memory bound")
    expected = {f"{index:08d}.png" for index in range(count)}
    for folder, field, gray in (("full_imgs", "frame_sha256", False),
                                ("alpha", "alpha_sha256", True), ("mask", "jaw_sha256", True)):
        parent = directory / folder
        reject_links(parent)
        if not parent.is_dir() or {path.name for path in parent.iterdir()} != expected:
            raise ValueError("Incomplete or unexpected prepared frame set")
        hashes = info.get(field)
        if type(hashes) is not list or len(hashes) != count or any(
                type(value) is not str or not _HASH.fullmatch(value) for value in hashes):
            raise ValueError("Prepared cache requires complete SHA-256 digests")
        for index in range(count):
            path = parent / f"{index:08d}.png"
            mask = mask_boxes[index]
            geometry = (mask[2] - mask[0], mask[3] - mask[1]) if folder == "mask" else (width, height)
            _png_header(path, geometry, gray)
            disk_bytes += path.stat().st_size
            if disk_bytes > MAX_CACHE_BYTES:
                raise ValueError("Prepared cache exceeds its disk bound")
            if sha256(path) != hashes[index]:
                raise ValueError("Prepared cache digest mismatch")
            if deep:
                _verify_png(path)
    latent_hash = info.get("latents_sha256")
    if type(latent_hash) is not str or not _HASH.fullmatch(latent_hash) or sha256(directory / "latents.pt") != latent_hash:
        raise ValueError("Prepared latent digest mismatch")
    for name, field in (("coords.pkl", "coords_sha256"), ("mask_coords.pkl", "mask_coords_sha256")):
        if field in info and info[field] != sha256(directory / name):
            raise ValueError("Prepared coordinate digest mismatch")
    if deep:
        read_latent_cache(directory / "latents.pt", count)
    return {"info": info, "frame_count": count, "width": width, "height": height,
            "source_fps": 25, "neutral_frame": neutral, "disk_bytes": disk_bytes,
            "decoded_bytes": decoded, "ready_sha256": sha256(directory / "ready.json"),
            "face_boxes": boxes, "mask_boxes": mask_boxes}


def read_latent_cache(path, count):
    """Bounded server helper: weights-only CPU loading, never CUDA residency."""
    _integer(count, 2, MAX_FRAMES, "latent frame count")
    _regular_file(Path(path), MAX_LATENT_BYTES)
    try:
        # Official torch.save uses an uncompressed ZIP. Inspect storage sizes
        # before torch.load so a tiny compressed tensor bomb cannot allocate RAM.
        with zipfile.ZipFile(path) as archive:
            members = archive.infolist()
            if (len(members) > MAX_FRAMES * 2 + 16
                    or sum(item.file_size for item in members) > MAX_LATENT_BYTES
                    or any(item.compress_type != zipfile.ZIP_STORED or item.file_size < 0
                           or item.filename.startswith(("/", "\\"))
                           or ".." in item.filename.replace("\\", "/").split("/")
                           for item in members)):
                raise ValueError("Prepared latent archive exceeds its storage bound")
        import torch
        latents = torch.load(path, map_location="cpu", weights_only=True)
        if (type(latents) is not list or len(latents) != count or any(
                not isinstance(value, torch.Tensor) or tuple(value.shape) != (1, 8, 32, 32)
                or value.dtype not in (torch.float16, torch.float32)
                or not torch.isfinite(value).all().item() for value in latents)):
            raise ValueError("Prepared latent count, shape or values are invalid")
    except Exception as error:
        raise ValueError("Prepared latent cache failed weights-only CPU validation") from error
    return latents


class MotionLibrary(dict):
    """JSON-safe descriptor with server-only root stored outside mapping keys."""
    def __init__(self, descriptor, root, profile):
        super().__init__(descriptor)
        self._root = local_directory(root)
        self._profile = profile

    def public_descriptor(self):
        # Round-trip creates an independent JSON-safe view without local fields.
        return json.loads(json.dumps(self))


def empty_motion_descriptor(profile):
    return {"version": MANIFEST_VERSION, "profile_id": _profile_id(profile), "available": [],
            "actions": {}, "fallback_policy": "stable_body", "local_only": True,
            "fallback": "stable-pose", "generation": "reviewed_recordings_only"}


def _validated_action(action, cache):
    if type(action) is not dict or set(action) != _ACTION_KEYS or action.get("cue") not in CUES:
        raise ValueError("Invalid or unknown semantic motion registration")
    validate_asset_id(action.get("asset_id"))
    count = cache["frame_count"]
    start = _integer(action.get("frame_start"), 0, count - 1, "action start")
    end = _integer(action.get("frame_end"), start, count - 1, "action end")
    if (action.get("reviewed") is not True or type(action.get("neutral_start")) is not int
            or type(action.get("neutral_end")) is not int
            or action["neutral_start"] != start or action["neutral_end"] != end
            or action.get("ready_sha256") != cache["ready_sha256"]):
        raise ValueError("Motion requires reviewed neutral endpoints and an unchanged ready cache")
    return {**action, "frame_count": count, "source_fps": cache["source_fps"],
            "width": cache["width"], "height": cache["height"],
            "duration_ms": (end - start + 1) * 40, "playback": "recorded_once_then_hold"}


def load_motion_manifest(root, profile):
    """Return a JSON-safe descriptor containing no filesystem/private paths.

    A missing registry is an honest empty library. A malformed registry fails
    closed, allowing callers to report it unavailable and hold the neutral body.
    No cache is read at all when actions are empty or the selected profile is a
    still photo. All registered assets are integrity checked one at a time.
    """
    descriptor = MotionLibrary(empty_motion_descriptor(profile), root, profile)
    directory = registry_directory(root)
    path = directory / "manifest.json"
    reject_links(path)
    if not path.exists():
        return descriptor
    manifest = _read_json(path, MAX_MANIFEST_BYTES)
    if (set(manifest) != {"version", "profile_id", "actions"}
            or type(manifest.get("version")) is not int or manifest["version"] != MANIFEST_VERSION
            or manifest.get("profile_id") != "teacher_video_v1"
            or type(manifest.get("actions")) is not list or len(manifest["actions"]) > len(CUES)):
        raise ValueError("Invalid bounded local motion manifest")
    if descriptor["profile_id"] != manifest["profile_id"]:
        return descriptor
    caches, actions, total = {}, {}, 0
    for action in manifest["actions"]:
        if type(action) is not dict:
            raise ValueError("Invalid semantic motion action")
        asset_id = validate_asset_id(action.get("asset_id"))
        if asset_id not in caches:
            cache = inspect_prepared_cache(resolve_cache_directory(root, profile, asset_id), profile=profile)
            caches[asset_id] = cache
            if asset_id != "profile":
                total += cache["disk_bytes"]
            if total > MAX_LIBRARY_BYTES:
                raise ValueError("Local motion library exceeds its storage bound")
        validated = _validated_action(action, caches[asset_id])
        if validated["cue"] in actions:
            raise ValueError("Duplicate semantic motion cue")
        actions[validated["cue"]] = validated
    descriptor["actions"] = actions
    descriptor["available"] = [cue for cue in CUES if cue in actions]
    return descriptor


def load_motion_cache(library, asset_id):
    """Decode one registered asset on CPU; return MuseTalk's five parts + alpha.

    Result: (RGB_frames, BGR_jaw_masks, face_coords, mask_coords,
             CPU_latents, grayscale_alpha_frames).
    The server must retain at most one external tuple, release it when switching
    assets, and transfer only the current inference batch's latents to CUDA.
    """
    if not isinstance(library, MotionLibrary):
        raise ValueError("Cache loading requires a locally validated motion library")
    validate_asset_id(asset_id)
    registered = [action for action in library["actions"].values()
                  if action["asset_id"] == asset_id]
    if not registered:
        raise ValueError("Requested motion cache is not registered")
    directory = resolve_cache_directory(library._root, library._profile, asset_id)
    cache = inspect_prepared_cache(directory, profile=library._profile)
    if any(action["ready_sha256"] != cache["ready_sha256"] for action in registered):
        raise ValueError("Registered motion cache changed after planning")
    import cv2
    import numpy as np

    rgb, masks, alpha = [], [], []
    for index in range(cache["frame_count"]):
        name = f"{index:08d}.png"
        for folder, destination, flag, expected in (
                ("full_imgs", rgb, cv2.IMREAD_COLOR, (cache["height"], cache["width"], 3)),
                ("mask", masks, cv2.IMREAD_COLOR,
                 (cache["mask_boxes"][index][3] - cache["mask_boxes"][index][1],
                  cache["mask_boxes"][index][2] - cache["mask_boxes"][index][0], 3)),
                ("alpha", alpha, cv2.IMREAD_GRAYSCALE, (cache["height"], cache["width"]))):
            path = directory / folder / name
            _regular_file(path, MAX_FILE_BYTES)
            with path.open("rb") as source:
                data = source.read(MAX_FILE_BYTES + 1)
            if len(data) > MAX_FILE_BYTES:
                raise ValueError("Registered motion image changed beyond its size bound")
            field = {"full_imgs": "frame_sha256", "mask": "jaw_sha256", "alpha": "alpha_sha256"}[folder]
            if hashlib.sha256(data).hexdigest() != cache["info"][field][index]:
                raise ValueError("Registered motion image changed during decoding")
            frame = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), flag)
            if frame is None or frame.shape != expected:
                raise ValueError("Registered motion image failed safe decoding")
            destination.append(frame)
    latents = read_latent_cache(directory / "latents.pt", cache["frame_count"])
    return rgb, masks, cache["face_boxes"], cache["mask_boxes"], latents, alpha


def plan_motion(cue, available=None, *, neutral_frame=0):
    """Deterministic plan from a validated descriptor; no random/repeat policy."""
    if type(cue) is not str or cue not in CUES:
        raise ValueError("Unknown semantic motion cue")
    neutral_frame = _integer(neutral_frame, 0, MAX_FRAMES - 1, "stable neutral frame")
    if available is None:
        actions = {}
    elif isinstance(available, dict):
        actions = available.get("actions", available)
        if not isinstance(actions, dict):
            raise ValueError("Invalid available motion descriptor")
    else:
        # Names alone do not establish a reviewed recording or safe frame range.
        raise ValueError("Motion planning requires validated action descriptors")
    action = actions.get(cue)
    if action is None:
        return {"cue": cue, "mode": "stable_body", "asset_id": "profile",
                "frame_start": neutral_frame, "frame_end": neutral_frame,
                "hold_frame": neutral_frame, "recorded": False}
    if not isinstance(action, dict) or action.get("cue") != cue or action.get("reviewed") is not True:
        raise ValueError("Motion planning requires a reviewed recording")
    validate_asset_id(action.get("asset_id"))
    count = _integer(action.get("frame_count"), 2, MAX_FRAMES, "prepared frame count")
    start = _integer(action.get("frame_start"), 0, count - 1, "action start")
    end = _integer(action.get("frame_end"), start, count - 1, "action end")
    if action.get("neutral_start") != start or action.get("neutral_end") != end:
        raise ValueError("Motion planning requires neutral endpoints")
    return {"cue": cue, "mode": "recorded_once_then_hold", "asset_id": action["asset_id"],
            "frame_start": start, "frame_end": end, "hold_frame": end, "recorded": True}


def motion_frame_index(plan, source_index):
    """Use this same forward-only index for RGB/latent/coords/jaw mask/alpha."""
    source_index = _integer(source_index, 0, 2 ** 31 - 1, "motion source index")
    if not isinstance(plan, dict) or plan.get("mode") not in ("stable_body", "recorded_once_then_hold"):
        raise ValueError("Invalid semantic motion plan")
    start = _integer(plan.get("frame_start"), 0, MAX_FRAMES - 1, "plan start")
    end = _integer(plan.get("frame_end"), start, MAX_FRAMES - 1, "plan end")
    if plan.get("mode") == "stable_body" and start != end:
        raise ValueError("Stable body requires a single fixed frame")
    return min(start + source_index, end)
