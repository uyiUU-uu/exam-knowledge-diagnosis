"""Explicit local import/annotation of completed MuseTalk recording caches.

No raw video, URL, model installation, profile overwrite or GPU use is allowed.
Run with the isolated runtime Python so weights-only PyTorch checks are present.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import tempfile
from pathlib import Path

try:
    from .motion_library import (CUES, MAX_CACHE_BYTES, MAX_FILE_BYTES, MAX_LIBRARY_BYTES, MAX_MANIFEST_BYTES,
        inspect_prepared_cache, load_motion_manifest, local_directory, registry_directory,
        reject_links, resolve_cache_directory, sha256, validate_asset_id, _read_json,
        _validated_action)
except ImportError:
    from motion_library import (CUES, MAX_CACHE_BYTES, MAX_FILE_BYTES, MAX_LIBRARY_BYTES, MAX_MANIFEST_BYTES,
        inspect_prepared_cache, load_motion_manifest, local_directory, registry_directory,
        reject_links, resolve_cache_directory, sha256, validate_asset_id, _read_json,
        _validated_action)

PROFILE = "teacher_video_v1"


def _manifest(root):
    directory = registry_directory(root)
    path = directory / "manifest.json"
    if path.exists():
        load_motion_manifest(root, PROFILE)
        return _read_json(path, MAX_MANIFEST_BYTES)
    return {"version": 1, "profile_id": PROFILE, "actions": []}


def _write_manifest(root, manifest):
    directory = registry_directory(root)
    directory.mkdir(exist_ok=True)
    reject_links(directory)
    data = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if len(data) > MAX_MANIFEST_BYTES:
        raise ValueError("Motion manifest exceeds its size bound")
    descriptor, temporary = tempfile.mkstemp(prefix=".manifest-", suffix=".json", dir=directory)
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(data)
        reject_links(directory / "manifest.json")
        os.replace(temporary, directory / "manifest.json")
    finally:
        if Path(temporary).exists():
            Path(temporary).unlink()


def initialize_library(root):
    manifest = _manifest(root)
    if not (registry_directory(root) / "manifest.json").exists():
        _write_manifest(root, manifest)
    return load_motion_manifest(root, PROFILE)


def _action(cue, asset_id, start, end, cache, reviewed_neutral_endpoints):
    if reviewed_neutral_endpoints is not True:
        raise ValueError("Explicit human review of neutral action endpoints is required")
    action = {"cue": cue, "asset_id": asset_id, "frame_start": start, "frame_end": end,
              "neutral_start": start, "neutral_end": end, "reviewed": True,
              "ready_sha256": cache["ready_sha256"]}
    _validated_action(action, cache)
    return action


def register_motion(root, cue, *, asset_id="profile", start, end, reviewed_neutral_endpoints=False):
    """Annotate a reviewed real interval, preserving every source/cache file."""
    manifest = _manifest(root)
    if cue in {action["cue"] for action in manifest["actions"]}:
        raise ValueError("Semantic cue already registered; no implicit overwrite")
    cache = inspect_prepared_cache(resolve_cache_directory(root, PROFILE, asset_id), deep=True)
    action = _action(cue, asset_id, start, end, cache, reviewed_neutral_endpoints)
    _write_manifest(root, {**manifest, "actions": [*manifest["actions"], action]})
    return load_motion_manifest(root, PROFILE)


def _copy_regular(source, target):
    reject_links(source)
    before = source.stat()
    bound = 65536 if source.name in ("coords.pkl", "mask_coords.pkl") else MAX_FILE_BYTES
    if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= bound:
        raise ValueError("Prepared asset must be a bounded regular local file")
    descriptor = os.open(source, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    with os.fdopen(descriptor, "rb") as input_file:
        after = os.fstat(input_file.fileno())
        if (before.st_dev, before.st_ino, before.st_size) != (after.st_dev, after.st_ino, after.st_size):
            raise ValueError("Prepared cache changed during import")
        with target.open("xb") as output:
            copied = 0
            while True:
                block = input_file.read(1024 * 1024)
                if not block:
                    break
                copied += len(block)
                if copied > before.st_size or copied > bound:
                    raise ValueError("Prepared cache grew during import")
                output.write(block)
            if copied != before.st_size:
                raise ValueError("Prepared cache changed length during import")


def _sanitized_ready(source, cache):
    info = cache["info"]
    return {"avatar_id": PROFILE, "status": "ready", "completion_validated": True,
            "local_only": True, "model": "MuseTalk 1.5", "size": [cache["width"], cache["height"]],
            "frame_count": cache["frame_count"], "source_fps": 25,
            "neutral_frame": cache["neutral_frame"], "face_boxes": cache["face_boxes"],
            "frame_sha256": info["frame_sha256"], "alpha_sha256": info["alpha_sha256"],
            "jaw_sha256": info["jaw_sha256"], "latents_sha256": info["latents_sha256"],
            "coords_sha256": sha256(source / "coords.pkl"),
            "mask_coords_sha256": sha256(source / "mask_coords.pkl"),
            "transport": {"layout": "rgb-alpha-side-by-side-v1", "width": cache["width"],
                          "height": cache["height"]},
            "motion": "reviewed real recording; no generated body or transitions"}


def _existing_storage(assets):
    if not assets.exists():
        return 0
    reject_links(assets)
    total, entries = 0, list(assets.iterdir())
    if len(entries) >= len(CUES):
        raise ValueError("Motion library asset count bound reached")
    for directory in entries:
        validate_asset_id(directory.name)
        total += inspect_prepared_cache(directory)["disk_bytes"]
    return total


def import_motion_cache(root, source_prepared_cache, cue, *, asset_id, start, end,
                        reviewed_neutral_endpoints=False):
    """Copy only validated prepared files into a fixed, new library asset ID."""
    root = local_directory(root)
    source = local_directory(source_prepared_cache)
    asset_id = validate_asset_id(asset_id)
    if asset_id == "profile":
        raise ValueError("The profile asset ID is reserved for the original cache")
    manifest = _manifest(root)
    if cue in {action["cue"] for action in manifest["actions"]}:
        raise ValueError("Semantic cue already registered; no implicit overwrite")
    directory = registry_directory(root)
    assets, target = directory / "assets", directory / "assets" / asset_id
    reject_links(assets)
    reject_links(target)
    if target.exists():
        raise ValueError("Motion asset already exists; no implicit overwrite")
    if source == directory or directory in source.parents:
        raise ValueError("Import source must be an independent prepared cache")
    cache = inspect_prepared_cache(source, deep=True)
    _action(cue, asset_id, start, end, cache, reviewed_neutral_endpoints)
    profile_cache = inspect_prepared_cache(resolve_cache_directory(root, PROFILE, "profile"))
    if (cache["width"], cache["height"]) != (profile_cache["width"], profile_cache["height"]):
        raise ValueError("Imported motion must match the original avatar geometry")
    total = _existing_storage(assets)
    if cache["disk_bytes"] > MAX_CACHE_BYTES or total + cache["disk_bytes"] > MAX_LIBRARY_BYTES:
        raise ValueError("Motion library storage bound reached")
    directory.mkdir(exist_ok=True)
    assets.mkdir(exist_ok=True)
    reject_links(assets)
    stage = Path(tempfile.mkdtemp(prefix=".import-", dir=assets))
    installed = False
    try:
        for folder in ("full_imgs", "mask", "alpha"):
            (stage / folder).mkdir()
            for index in range(cache["frame_count"]):
                name = f"{index:08d}.png"
                _copy_regular(source / folder / name, stage / folder / name)
        for name in ("coords.pkl", "mask_coords.pkl", "latents.pt"):
            _copy_regular(source / name, stage / name)
        with (stage / "ready.json").open("x", encoding="utf-8") as output:
            json.dump(_sanitized_ready(source, cache), output, ensure_ascii=False, indent=2)
            output.write("\n")
        imported = inspect_prepared_cache(stage, deep=True)
        action = _action(cue, asset_id, start, end, imported, reviewed_neutral_endpoints)
        # Installing a new directory preserves all original prepared/profile assets.
        if target.exists():
            raise ValueError("Motion asset appeared during import; no overwrite")
        os.rename(stage, target)
        installed = True
        _write_manifest(root, {**manifest, "actions": [*manifest["actions"], action]})
    finally:
        # Only the exact self-created unpublished stage is eligible for cleanup.
        if not installed and stage.exists() and stage.parent.resolve() == assets.resolve():
            reject_links(stage)
            shutil.rmtree(stage)
    return load_motion_manifest(root, PROFILE)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path, help="Existing local runtime root")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="Create an honest empty manifest if none exists")
    register = commands.add_parser("register-cache", help="Annotate a prepared profile/library interval")
    register.add_argument("--asset-id", default="profile")
    importer = commands.add_parser("import-cache", help="Validate and copy an independent prepared cache")
    importer.add_argument("--source-prepared-cache", required=True, type=Path)
    importer.add_argument("--asset-id", required=True)
    for command in (register, importer):
        command.add_argument("--cue", required=True, choices=CUES)
        command.add_argument("--start", required=True, type=int, help="Inclusive 25 fps source frame")
        command.add_argument("--end", required=True, type=int, help="Inclusive neutral ending frame")
        command.add_argument("--reviewed-neutral-endpoints", action="store_true", required=True)
    args = parser.parse_args(argv)
    try:
        if not args.root.is_absolute():
            raise ValueError("Runtime root must be an explicit absolute local directory")
        if args.command == "init":
            result = initialize_library(args.root)
        else:
            options = dict(asset_id=args.asset_id, start=args.start, end=args.end,
                           reviewed_neutral_endpoints=args.reviewed_neutral_endpoints)
            if args.command == "register-cache":
                result = register_motion(args.root, args.cue, **options)
            else:
                if not args.source_prepared_cache.is_absolute():
                    raise ValueError("Prepared source must be an explicit absolute local directory")
                result = import_motion_cache(args.root, args.source_prepared_cache, args.cue, **options)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (ValueError, OSError):
        # Paths/recording names from OS exceptions must not become public output.
        parser.exit(2, "Motion library operation failed local validation; no source was modified.\n")


if __name__ == "__main__":
    raise SystemExit(main())
