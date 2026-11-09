"""Read-only real forward-loop seam comparison; writes only a separate QA sheet."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from prepare_video_avatar import cache_directory, read_png


def main():
    import cv2
    import numpy as np
    from PIL import Image, ImageDraw

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("D:/数字人"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--frames", nargs=4, type=int, default=[60, 65, 81, 215])
    parser.add_argument("--end", type=int, default=215)
    args = parser.parse_args()
    cache = cache_directory(args.root)
    if cache == args.output.resolve() or cache in args.output.resolve().parents:
        raise RuntimeError("Seam QA output must not alter the avatar cache")
    manifest = json.loads((cache / "ready.json").read_text(encoding="utf-8"))
    samples = args.frames
    if any(not 0 <= index < manifest["frame_count"] for index in [*samples, args.end]):
        raise RuntimeError("Out-of-range real source frame")
    sheet = Image.new("RGB", (1080, 780), "#e8edf3")
    draw = ImageDraw.Draw(sheet)
    metrics = []
    end_box = manifest["face_boxes"][args.end]
    end_alpha = read_png(cache / "alpha" / f"{args.end:08d}.png", cv2, np, gray=True) >= 128
    for column, index in enumerate(samples):
        bgr = read_png(cache / "full_imgs" / f"{index:08d}.png", cv2, np)
        alpha = read_png(cache / "alpha" / f"{index:08d}.png", cv2, np, gray=True)
        rgb = Image.fromarray(bgr[:, :, ::-1]).resize((270, 360))
        matte = Image.fromarray(alpha).resize((270, 360))
        for row, color in enumerate(("#142238", "#ffffff")):
            composed = Image.new("RGB", rgb.size, color)
            composed.paste(rgb, (0, 0), matte)
            sheet.paste(composed, (column * 270, row * 390 + 25))
            draw.text((column * 270 + 4, row * 390 + 5), f"real source frame {index} ({index / 25:.2f}s)", fill="#152841")
        box = manifest["face_boxes"][index]
        distance = np.hypot((box[0] + box[2] - end_box[0] - end_box[2]) / 2,
                            (box[1] + box[3] - end_box[1] - end_box[3]) / 2)
        binary = alpha >= 128
        metrics.append({"start": index, "end": args.end, "face_center_delta_px": round(float(distance), 3),
                        "silhouette_iou": round(float((binary & end_alpha).sum() / (binary | end_alpha).sum()), 5)})
    args.output.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(args.output, quality=92)
    print(json.dumps({"cache_unchanged": True, "real_frames_only": True, "metrics": metrics}), flush=True)


if __name__ == "__main__":
    main()
