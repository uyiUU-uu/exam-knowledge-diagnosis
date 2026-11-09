"""Prepare a single user-owned photo for real audio-driven MuseTalk inference.

Uses OpenCV's bundled face detector, the original MuseTalk face mask and VAE.
No dlib/MMLab build, cloud upload, invented facial motion, or model training.
Generated cache is separate from the untouched original image.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pickle
import sys
from pathlib import Path

from verified_weights import convert_resnet


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path("D:/数字人"))
    args = parser.parse_args()
    root = args.root.resolve()
    os.environ["HF_HOME"] = str(root / "cache" / "huggingface")
    os.environ["TORCH_HOME"] = str(root / "cache" / "torch")
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.chdir(root / "LiveTalking")
    sys.path.insert(0, str(root / "MuseTalk"))
    sys.path.insert(0, str(root / "LiveTalking"))
    import cv2
    import shutil
    import numpy as np
    import torch
    from avatars.musetalk.models.vae import VAE
    from musetalk.utils.face_parsing import FaceParsing
    from musetalk.utils.blending import get_image_prepare_material

    torch.set_num_threads(2)
    if not torch.cuda.is_available():
        raise RuntimeError("CUDA not available in the isolated environment")
    original = root / "assets" / "teacher-original.jpg"
    image = cv2.imdecode(np.frombuffer(original.read_bytes(), dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise RuntimeError("Portrait unreadable")
    # Encoding a tall full-resolution frame costs CPU; preserve aspect, no facial edits.
    scale = min(1.0, 720 / image.shape[0])
    image = cv2.resize(image, (int(image.shape[1] * scale), int(image.shape[0] * scale)))
    # OpenCV's Windows file loader may reject the Chinese venv path. Keep the
    # official bundled XML intact and open via an ASCII path relative to cwd.
    cascade = Path("data/local_prepare/haarcascade_frontalface_default.xml")
    cascade.parent.mkdir(parents=True, exist_ok=True)
    if not cascade.exists():
        shutil.copyfile(Path(cv2.data.haarcascades) / cascade.name, cascade)
    detector = cv2.CascadeClassifier(cascade.as_posix())
    if detector.empty():
        raise RuntimeError("Bundled face detector could not be loaded")
    faces = detector.detectMultiScale(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY),
                                     scaleFactor=1.05, minNeighbors=6, minSize=(80, 80))
    if len(faces) != 1:
        raise RuntimeError("A single frontal face is required; original preserved")
    x, y, width, height = [int(v) for v in faces[0]]
    box = [max(0, x - width // 12), max(0, y - height // 12),
           min(image.shape[1], x + width + width // 12),
           min(image.shape[0], y + height + height // 10)]
    avatar = root / "LiveTalking" / "data" / "avatars" / "teacher_photo_v1"
    if (avatar / "ready.json").exists():
        print("Existing avatar cache preserved.", flush=True)
        return
    (avatar / "full_imgs").mkdir(parents=True, exist_ok=True)
    (avatar / "mask").mkdir(parents=True, exist_ok=True)
    x1, y1, x2, y2 = box
    crop = cv2.resize(image[y1:y2, x1:x2], (256, 256), interpolation=cv2.INTER_LANCZOS4)
    vae = VAE(model_path="models/sd-vae", use_float16=True)
    with torch.inference_mode():
        latent = vae.get_latents_for_unet(crop).detach().cpu()
    del vae
    torch.cuda.empty_cache()
    # This one official ResNet file uses PyTorch's old tar format. Convert the
    # SHA256-pinned file locally; upstream then loads the derived Tensor-only
    # zip with the default restricted loader. Never disable that loader globally.
    modern_resnet = convert_resnet(root, torch)
    class VerifiedFaceParsing(FaceParsing):
        def model_init(self):
            return super().model_init(resnet_path=str(modern_resnet))
    parser_model = VerifiedFaceParsing(left_cheek_width=90, right_cheek_width=90)
    mask, crop_box = get_image_prepare_material(image, box, fp=parser_model, mode="jaw")
    # MuseTalk PIL crops pad beyond the image, whereas LiveTalking NumPy blend
    # does not. Clip both the mask and coordinates consistently for that blend.
    left, top, right, bottom = crop_box
    clipped = [max(0, left), max(0, top), min(image.shape[1], right), min(image.shape[0], bottom)]
    mask = mask[clipped[1] - top:clipped[3] - top, clipped[0] - left:clipped[2] - left]
    crop_box = clipped
    if mask.size == 0 or not (clipped[0] <= x1 < x2 <= clipped[2] and clipped[1] <= y1 < y2 <= clipped[3]):
        raise RuntimeError("Prepared mask does not cover the face")
    # PNG encoding supports non-ASCII paths (cv2.imwrite does not on some Windows builds).
    for path, frame in [(avatar / "full_imgs" / "00000000.png", image),
                        (avatar / "mask" / "00000000.png", mask)]:
        ok, encoded = cv2.imencode(".png", frame)
        if not ok:
            raise RuntimeError("Failed to encode prepared avatar")
        path.write_bytes(encoded.tobytes())
    with (avatar / "coords.pkl").open("wb") as output:
        pickle.dump([box], output)
    with (avatar / "mask_coords.pkl").open("wb") as output:
        pickle.dump([crop_box], output)
    torch.save([latent], avatar / "latents.pt")
    info = {"avatar_id": "teacher_photo_v1", "photo_sha256": hashlib.sha256(original.read_bytes()).hexdigest(),
            "size": [image.shape[1], image.shape[0]], "face_box": box,
            "model": "MuseTalk 1.5", "motion": "audio-driven lip sync; no fabricated idle gestures"}
    (avatar / "ready.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Prepared user avatar: {image.shape[1]}x{image.shape[0]}, face detected, real VAE cache.", flush=True)


if __name__ == "__main__":
    main()
