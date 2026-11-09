"""Inspect an already prepared alpha without model inference or source edits."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    from PIL import Image, ImageDraw

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--alpha", type=Path, default=PROJECT / "frontend/assets/teacher-person-alpha.png")
    parser.add_argument("--manifest", type=Path, default=PROJECT / "frontend/assets/teacher-person-alpha.json")
    parser.add_argument("--portrait", type=Path, default=PROJECT / "frontend/assets/teacher-portrait.jpg")
    parser.add_argument("--frame", type=Path, default=Path("D:/数字人/LiveTalking/data/avatars/teacher_photo_v1/full_imgs/00000000.png"))
    parser.add_argument("--preview", type=Path, default=Path("D:/数字人/logs/person-alpha-preview.png"))
    args = parser.parse_args()
    metadata = json.loads(args.manifest.read_text(encoding="utf-8"))
    assert digest(args.portrait) == metadata["portrait_sha256"], "Original portrait changed"
    assert digest(args.frame) == metadata["prepared_frame_sha256"], "Prepared frame changed"
    assert digest(args.alpha) == metadata["mask_sha256"], "Alpha digest mismatch"
    mask = Image.open(args.alpha).convert("RGBA")
    frame = Image.open(args.frame).convert("RGBA")
    assert frame.size == mask.size == tuple(metadata["mask_size"]), "Alpha dimensions mismatch"
    alpha = mask.getchannel("A")
    assert alpha.getextrema() == (0, 255), "Alpha is not truly transparent"
    frame.putalpha(alpha)
    width, height = frame.size
    dark = Image.new("RGBA", (width, height), (13, 22, 40, 255))
    checker = Image.new("RGBA", (width, height), (210, 218, 229, 255))
    painter = ImageDraw.Draw(checker)
    for y in range(0, height, 24):
        for x in range(0, width, 24):
            if (x // 24 + y // 24) % 2:
                painter.rectangle((x, y, x + 23, y + 23), fill=(241, 244, 248, 255))
    preview = Image.new("RGB", (width * 2, height))
    preview.paste(Image.alpha_composite(dark, frame).convert("RGB"), (0, 0))
    preview.paste(Image.alpha_composite(checker, frame).convert("RGB"), (width, 0))
    args.preview.parent.mkdir(parents=True, exist_ok=True)
    preview.save(args.preview, format="PNG")
    counts = alpha.histogram()
    total = width * height
    print(json.dumps({"verified": True, "mask_size": [width, height],
                      "transparent_pixels": counts[0], "opaque_pixels": counts[255],
                      "edge_pixels": total - counts[0] - counts[255],
                      "source_unchanged": True, "preview": str(args.preview.resolve())}, ensure_ascii=False))


if __name__ == "__main__":
    main()
