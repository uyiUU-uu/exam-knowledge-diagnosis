"""Download only inference assets from the repositories used by MuseTalk's authors.

No photo, classroom data, credentials or inference requests are sent. Each repo
is pinned to a resolved commit and every downloaded file is content-verified.
Partial transfers are resumable. Do not run upstream's all-model downloader.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ASSETS = {
    "TMElyralab/MuseTalk": {
        "musetalkV15/musetalk.json": "musetalkV15/musetalk.json",
        "musetalkV15/unet.pth": "musetalkV15/unet.pth",
        "LICENSE.txt": "licenses/MuseTalk.txt",
    },
    "stabilityai/sd-vae-ft-mse": {
        "config.json": "sd-vae/config.json",
        "diffusion_pytorch_model.bin": "sd-vae/diffusion_pytorch_model.bin",
        "README.md": "licenses/sd-vae-model-card.md",
    },
    "openai/whisper-tiny": {
        "config.json": "whisper/config.json",
        "pytorch_model.bin": "whisper/pytorch_model.bin",
        "preprocessor_config.json": "whisper/preprocessor_config.json",
        "README.md": "licenses/whisper-model-card.md",
    },
    "ManyOtherFunctions/face-parse-bisent": {
        "79999_iter.pth": "face-parse-bisent/79999_iter.pth",
        "resnet18-5c106cde.pth": "face-parse-bisent/resnet18-5c106cde.pth",
    },
}

PARALLEL_THRESHOLD = 512 * 1024 * 1024
RANGE_SIZE = 64 * 1024 * 1024
RANGE_WORKERS = 4
READ_SIZE = 1024 * 1024


class RangeProtocolError(RuntimeError):
    """Sanitized protocol failure: never include a redirected/signed CDN URL."""


def _validate_response(response, start: int, end: int, total: int, *, ranged: bool):
    status = response.status
    if ranged or status == 206:
        if status != 206:
            raise RangeProtocolError("Server did not honor the requested byte range; partial preserved")
        match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
        if not match or tuple(map(int, match.groups())) != (start, end, total):
            raise RangeProtocolError("Invalid Content-Range; partial preserved")
    elif status != 200:
        raise RangeProtocolError("Unexpected download status; partial preserved")
    encoding = response.headers.get("Content-Encoding", "identity").strip().lower()
    if encoding != "identity":
        raise RangeProtocolError("Unexpected encoded model response; partial preserved")
    length = response.headers.get("Content-Length")
    if length is not None and (not length.isdigit() or int(length) != end-start+1):
        raise RangeProtocolError("Invalid range content length; partial preserved")


def _download_range(url: str, partial: Path, start: int, end: int, total: int,
                    destination: str, *, force_range: bool = True):
    """Resume one bounded range. Metadata is checked before opening its output."""
    size = end-start+1
    for attempt in range(6):
        existing = partial.stat().st_size if partial.exists() else 0
        if existing > size:
            raise RuntimeError(f"Oversized partial asset preserved: {destination}")
        if existing == size:
            return
        current = start+existing
        ranged = force_range or bool(existing) or bool(start)
        headers = {"User-Agent": "C-Edu-local-avatar-assets/2", "Accept-Encoding": "identity"}
        if ranged:
            headers["Range"] = f"bytes={current}-{end}"
        try:
            request = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(request, timeout=120) as response:
                _validate_response(response, current, end, total, ranged=ranged)
                remaining = end-current+1
                with partial.open("ab") as output:
                    while remaining:
                        block = response.read(min(READ_SIZE, remaining+1))
                        if not block:
                            raise OSError("Truncated model range")
                        if len(block) > remaining:
                            raise RangeProtocolError("Oversized range body; partial preserved")
                        output.write(block)
                        remaining -= len(block)
                    if response.read(1):
                        raise RangeProtocolError("Oversized range body; partial preserved")
            return
        except RangeProtocolError:
            raise
        except (OSError, urllib.error.URLError) as error:
            # Network exceptions can include signed CDN URLs; never print or chain them.
            code = getattr(error, "code", None)
            category = f"HTTP {code}" if type(code) is int and 400 <= code <= 599 else "network/read"
            print(f"retry {destination} ({attempt + 1}/6, {category}); partial preserved", flush=True)
            if attempt < 5:
                time.sleep(min(2 ** attempt, 15))
    raise RuntimeError(f"Download retries exhausted: {destination}; partial preserved") from None


def download_parallel(url: str, partial: Path, total: int, destination: str = "asset"):
    """Download a pinned-size asset into .part, with four resumable 64 MiB workers.

    Reusable for another allowlisted official source. The caller MUST authenticate
    the URL/source and independently verify the pinned SHA256 before promotion;
    this function neither trusts a remote hash nor renames the final asset.
    ``destination`` is a safe display label, never a signed/CDN URL.
    """
    partial = Path(partial)
    if not isinstance(total,int) or isinstance(total,bool) or total <= 0:
        raise ValueError("Invalid download size")
    partial.parent.mkdir(parents=True,exist_ok=True)
    prefix = partial.stat().st_size if partial.exists() else 0
    if prefix > total:
        raise RuntimeError(f"Oversized partial asset preserved: {destination}")
    if prefix == total:
        return
    range_dir = partial.with_name(partial.name + ".ranges")
    range_dir.mkdir(parents=True, exist_ok=True)
    ranges = []
    for start in range((prefix//RANGE_SIZE)*RANGE_SIZE, total, RANGE_SIZE):
        end = min(start+RANGE_SIZE, total)-1
        chunk = range_dir / f"{start:012d}-{end:012d}.part"
        existing = chunk.stat().st_size if chunk.exists() else 0
        if existing > end-start+1:
            raise RuntimeError(f"Oversized range file preserved: {destination}")
        # Reuse the original .part, including its last, incompletely aligned segment.
        # Never reset/truncate it when the first server or range request fails.
        inherited = max(0, min(prefix, end+1)-start)
        if existing < inherited:
            with partial.open("rb") as source, chunk.open("ab") as output:
                source.seek(start+existing)
                left = inherited-existing
                while left:
                    block = source.read(min(READ_SIZE,left))
                    if not block:
                        raise RuntimeError(f"Partial changed during range preparation: {destination}")
                    output.write(block)
                    left -= len(block)
        ranges.append((chunk,start,end))
    with concurrent.futures.ThreadPoolExecutor(max_workers=RANGE_WORKERS) as pool:
        futures = [pool.submit(_download_range,url,chunk,start,end,total,destination)
                   for chunk,start,end in ranges]
        for future in concurrent.futures.as_completed(futures):
            future.result()
            completed = sum(min(chunk.stat().st_size,end-start+1) if chunk.exists() else 0
                            for chunk,start,end in ranges)
            before_grid = (prefix//RANGE_SIZE)*RANGE_SIZE
            print(f"{destination}: range download {(before_grid+completed) / total:.1%}", flush=True)
    # Workers never write the shared .part. Only the ordered concatenation does.
    with partial.open("ab") as output:
        downloaded = prefix
        for chunk,start,end in ranges:
            if chunk.stat().st_size != end-start+1:
                raise RuntimeError(f"Incomplete range preserved: {destination}")
            with chunk.open("rb") as source:
                source.seek(max(0,downloaded-start))
                left = end+1-downloaded
                while left:
                    block = source.read(min(READ_SIZE,left))
                    if not block:
                        raise RuntimeError(f"Range changed during assembly: {destination}")
                    output.write(block)
                    left -= len(block)
                    downloaded += len(block)
            print(f"{destination}: {downloaded / total:.1%}", flush=True)


def manifest(root: Path):
    lock = root / "models.lock.json"
    if lock.exists():
        return json.loads(lock.read_text(encoding="utf-8"))
    entries = []
    for repo, files in ASSETS.items():
        with urllib.request.urlopen(
            f"https://huggingface.co/api/models/{repo}?blobs=true", timeout=60
        ) as response:
            metadata = json.load(response)
        revision = metadata["sha"]
        siblings = {f["rfilename"]: f for f in metadata["siblings"]}
        for filename, destination in files.items():
            info = siblings[filename]
            entries.append({"repo": repo, "revision": revision, "file": filename,
                            "destination": destination, "size": info["size"],
                            "sha256": info.get("lfs", {}).get("sha256"),
                            "git_blob": info["blobId"]})
    lock.write_text(json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8")
    return entries


def valid(path: Path, entry: dict):
    if not path.is_file() or path.stat().st_size != entry["size"]:
        return False
    digest = hashlib.sha256() if entry["sha256"] else hashlib.sha1()
    if not entry["sha256"]:
        digest.update(f"blob {entry['size']}\0".encode())
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest() == (entry["sha256"] or entry["git_blob"])


def transfer(models: Path, entry: dict):
    # Validate a persisted lock instead of trusting arbitrary URLs/destination paths.
    if entry["repo"] not in ASSETS or entry["file"] not in ASSETS[entry["repo"]]:
        raise ValueError("Unknown model asset in lock")
    destination = ASSETS[entry["repo"]][entry["file"]]
    target = (models / destination).resolve()
    if not target.is_relative_to(models.resolve()):
        raise ValueError("Invalid model path")
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        if valid(target, entry):
            print(f"verified {destination}", flush=True)
            return
        raise RuntimeError(f"Existing asset failed verification; preserved: {destination}")
    partial = target.with_name(target.name + ".part")
    revision = entry["revision"]
    if len(revision) != 40 or any(c not in "0123456789abcdef" for c in revision):
        raise ValueError("Invalid model revision")
    url = (f"https://huggingface.co/{entry['repo']}/resolve/{revision}/"
           f"{urllib.parse.quote(entry['file'])}?download=true")
    size = entry["size"]
    if not isinstance(size,int) or isinstance(size,bool) or size <= 0:
        raise ValueError("Invalid model size")
    if size > PARALLEL_THRESHOLD:
        if not re.fullmatch(r"[0-9a-f]{64}", entry.get("sha256") or ""):
            raise ValueError("Large model requires a pinned SHA256")
        download_parallel(url,partial,size,destination)
    else:
        _download_range(url,partial,0,size-1,size,destination,force_range=False)
    if not valid(partial, entry):
        raise RuntimeError(f"Incomplete or invalid asset: {destination}; partial preserved")
    partial.replace(target)
    # Remove only this successfully verified asset's generated segments. Unknown
    # files in the directory are deliberately left untouched (no recursive delete).
    range_dir = partial.with_name(partial.name + ".ranges")
    if range_dir.is_dir():
        for start in range(0,size,RANGE_SIZE):
            end = min(start+RANGE_SIZE,size)-1
            chunk = range_dir / f"{start:012d}-{end:012d}.part"
            if chunk.is_file():
                chunk.unlink()
        try:
            range_dir.rmdir()
        except OSError:
            pass
    print(f"verified {destination}", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path("D:/数字人"))
    args = parser.parse_args()
    root = args.root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    entries = manifest(root)
    models = root / "LiveTalking" / "models"
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(lambda entry: transfer(models, entry), entries))
    print("All selected inference assets verified.", flush=True)


if __name__ == "__main__":
    main()
