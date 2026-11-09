"""Pinned Windows CUDA wheels from PyTorch's official index, never a mirror."""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import urllib.parse
import urllib.request
from pathlib import Path

WHEELS = {"torch": "2.9.1", "torchvision": "0.24.1", "torchaudio": "2.9.1"}


def metadata(package, version):
    index = f"https://download.pytorch.org/whl/cu128/{package}/"
    with urllib.request.urlopen(index, timeout=60) as response:
        document = response.read(4 * 1024 * 1024).decode()
    expected = f"{package}-{version}+cu128-cp312-cp312-win_amd64.whl"
    for href in re.findall(r'href=[\"\']([^\"\']+)[\"\']', document):
        url = urllib.parse.urljoin(index, html.unescape(href))
        parsed = urllib.parse.urlparse(url)
        if urllib.parse.unquote(parsed.path.rsplit("/", 1)[-1]) != expected:
            continue
        if parsed.scheme != "https" or parsed.hostname not in {"download.pytorch.org", "download-r2.pytorch.org"}:
            raise RuntimeError("Unexpected wheel host")
        digest = urllib.parse.parse_qs(parsed.fragment).get("sha256", [""])[0]
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise RuntimeError("Official wheel lacks SHA256")
        # Canonical documented PyTorch download host; the same public wheel
        # path/digest is listed by the official index (which may use its CDN).
        url = urllib.parse.urlunparse(parsed._replace(netloc="download.pytorch.org", fragment=""))
        probe = urllib.request.Request(url, headers={"Range": "bytes=0-0", "Accept-Encoding": "identity"})
        with urllib.request.urlopen(probe, timeout=60) as response:
            match = re.fullmatch(r"bytes 0-0/(\d+)", response.headers.get("Content-Range", ""))
            if response.status != 206 or not match or len(response.read(2)) != 1:
                raise RuntimeError("Official wheel range probe failed")
            size = int(match[1])
        return {"name": expected, "url": url, "sha256": digest, "git_blob": None, "size": size}
    raise RuntimeError("Pinned official Windows wheel not found")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path("D:/数字人"))
    parser.add_argument("--metadata-only", action="store_true")
    args = parser.parse_args()
    root = args.root.resolve()
    directory = root / "cache/cuda-wheels"
    directory.mkdir(parents=True, exist_ok=True)
    entries = [metadata(package, version) for package, version in WHEELS.items()]
    # Public source URLs and digests only; no signed CDN URLs or credentials.
    (directory / "wheels.lock.json").write_text(json.dumps(entries, indent=2), encoding="utf-8")
    for entry in entries:
        print(f"Official pinned wheel: {entry['name']} ({entry['size']} bytes)", flush=True)
    if args.metadata_only:
        return
    from download_models import valid, download_parallel
    for entry in entries:
        target = directory / entry["name"]
        if target.exists():
            if not valid(target, entry):
                raise RuntimeError("Existing wheel failed verification; preserved")
            continue
        partial = target.with_name(target.name + ".part")
        download_parallel(entry["url"], partial, entry["size"], entry["name"])
        if not valid(partial, entry):
            raise RuntimeError("Wheel failed size/SHA256 verification; partial preserved")
        partial.replace(target)
        print(f"Verified official GPU wheel: {entry['name']}", flush=True)


if __name__ == "__main__":
    main()
