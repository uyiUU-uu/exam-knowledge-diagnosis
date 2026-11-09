"""Create an independent fixed person alpha locally, with CPU-only inference.

No network, portrait edits, runtime cache changes, GPU inference, or fabricated
motion. Obtain the official public weights separately and verify their digest.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

WEIGHTS_NAME = "lraspp_mobilenet_v3_large-d234d4ea.pth"
WEIGHTS_URL = "https://download.pytorch.org/models/" + WEIGHTS_NAME
WEIGHTS_SHA256_PREFIX = "d234d4ea"
PROJECT = Path(__file__).resolve().parents[1]


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def largest_component(binary, cv2, np):
    count, labels, stats, _ = cv2.connectedComponentsWithStats(binary.astype(np.uint8), 8)
    if count < 2:
        raise RuntimeError("本机模型未找到人物轮廓；原图和现有数字人缓存未修改。")
    label = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    return (labels == label).astype(np.uint8)


def prepare(args):
    import cv2
    import numpy as np
    import torch
    from PIL import Image
    from torchvision.models.segmentation import LRASPP_MobileNet_V3_Large_Weights, lraspp_mobilenet_v3_large

    paths = {name: getattr(args, name).resolve() for name in ("portrait", "prepared_frame", "ready", "weights", "output", "manifest")}
    if len(set(paths.values())) != len(paths):
        raise RuntimeError("输入、遮罩及元数据必须使用不同文件，原图不能被覆盖。")
    if paths["output"].suffix.lower() != ".png" or paths["manifest"].suffix.lower() != ".json":
        raise RuntimeError("遮罩输出必须为独立 PNG，元数据必须为 JSON。")
    weight_hash = sha256(paths["weights"])
    if not weight_hash.startswith(WEIGHTS_SHA256_PREFIX):
        raise RuntimeError("权重 SHA256 与官方 Torchvision 校验前缀不符。")
    if args.weights_sha256 and weight_hash != args.weights_sha256.lower():
        raise RuntimeError("权重 SHA256 与已核查的完整摘要不符。")
    info = json.loads(paths["ready"].read_text(encoding="utf-8"))
    original_hash = sha256(paths["portrait"])
    if info.get("photo_sha256") != original_hash:
        raise RuntimeError("当前照片与已准备的数字人不一致；不生成错位遮罩。")
    frame_hash = sha256(paths["prepared_frame"])
    with Image.open(paths["portrait"]) as original:
        original_size = original.size
    with Image.open(paths["prepared_frame"]) as prepared:
        frame = prepared.convert("RGB")
    width, height = frame.size
    if info.get("size") != [width, height] or abs(original_size[0] / original_size[1] - width / height) > .001:
        raise RuntimeError("照片与视频帧尺寸映射不一致；不生成错位遮罩。")
    weights = LRASPP_MobileNet_V3_Large_Weights.COCO_WITH_VOC_LABELS_V1
    if weights.url != WEIGHTS_URL or weights.meta["categories"].index("person") != 15:
        raise RuntimeError("Torchvision 官方模型元数据不匹配。")
    torch.set_num_threads(2)
    # Passing both weights arguments as None prevents any implicit download.
    model = lraspp_mobilenet_v3_large(weights=None, weights_backbone=None, num_classes=21).cpu().eval()
    model.load_state_dict(torch.load(paths["weights"], map_location="cpu", weights_only=True))
    with torch.inference_mode():
        tensor = weights.transforms()(frame).unsqueeze(0).cpu()
        logits = model(tensor)["out"]
        logits = torch.nn.functional.interpolate(logits, size=(height, width), mode="bilinear", align_corners=False)
        probability = logits.softmax(dim=1)[0, 15].cpu().numpy()
    del model, tensor, logits
    component = largest_component(probability >= .45, cv2, np)
    ratio = float(component.mean())
    if not .10 < ratio < .93:
        raise RuntimeError("人物分割面积异常，需检查遮罩；原图未修改。")
    # Refine the semantic contour against this exact original frame. GrabCut
    # only produces labels; it never redraws facial or clothing pixels.
    inside = cv2.distanceTransform(component, cv2.DIST_L2, 5)
    contours, _ = cv2.findContours(component, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    envelope = np.zeros_like(component)
    contour = max(contours, key=cv2.contourArea)
    cv2.fillConvexPoly(envelope, cv2.convexHull(contour), 1)
    outside_envelope = cv2.distanceTransform(1 - envelope, cv2.DIST_L2, 5)
    labels = np.full((height, width), cv2.GC_PR_BGD, dtype=np.uint8)
    labels[component == 1] = cv2.GC_PR_FGD
    # A light shirt can resemble a gray wall. False semantic negatives inside
    # the person's convex envelope must remain revisable by image evidence.
    labels[(outside_envelope > 24) & (probability < .10)] = cv2.GC_BGD
    labels[(inside > 9) & (probability > .90)] = cv2.GC_FGD
    if not np.any(labels == cv2.GC_FGD) or not np.any(labels == cv2.GC_BGD):
        raise RuntimeError("分割缺少可靠的前景或背景，不生成透明遮罩。")
    rgb = np.asarray(frame)
    cv2.grabCut(cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR), labels, None,
                np.zeros((1, 65), np.float64), np.zeros((1, 65), np.float64), 3, cv2.GC_INIT_WITH_MASK)
    binary = largest_component((labels == cv2.GC_FGD) | (labels == cv2.GC_PR_FGD), cv2, np)
    # JPEG blocks in a low-contrast shirt/wall boundary create stair steps in
    # color-based labels. Regularize only the torso contour, preserving the
    # original high-detail head / face matte and all source RGB values.
    body_start = min(height, info["face_box"][3] + 8)
    body_contour = cv2.GaussianBlur(binary.astype(np.float32), (0, 0), 4)
    binary[body_start:] = (body_contour[body_start:] >= .5).astype(np.uint8)
    # A narrow 1-pixel alpha edge provides antialiasing on the true contour.
    # Beyond that edge the background is fully transparent, the person opaque.
    inside = cv2.distanceTransform(binary, cv2.DIST_L2, 5)
    outside = cv2.distanceTransform(1 - binary, cv2.DIST_L2, 5)
    alpha = cv2.GaussianBlur(binary * 255, (3, 3), .65)
    alpha[inside >= 2] = 255
    alpha[outside >= 2] = 0
    x1, y1, x2, y2 = info["face_box"]
    # The detector's enclosing box contains real background near its corners.
    # Verify the central face / lower mouth area rather than filling that box.
    face_width, face_height = x2 - x1, y2 - y1
    face_guard = [x1 + face_width // 4, y1 + face_height // 3,
                  x2 - face_width // 4, y1 + face_height * 4 // 5]
    face_alpha = alpha[face_guard[1]:face_guard[3], face_guard[0]:face_guard[2]]
    if not face_alpha.size or float((face_alpha == 255).mean()) < .995:
        raise RuntimeError("遮罩未完整覆盖嘴型变化区域，不生成可能裁剪面部的遮罩。 "
                           f"guard_opaque={float((face_alpha == 255).mean()):.6f}, "
                           f"foreground={float(binary.mean()):.6f}, "
                           f"semantic_guard={float(component[face_guard[1]:face_guard[3], face_guard[0]:face_guard[2]].mean()):.6f}")
    if float((alpha == 0).mean()) < .10:
        raise RuntimeError("背景透明面积异常，不生成无效遮罩。")
    rgba = np.full((height, width, 4), 255, dtype=np.uint8)
    rgba[:, :, 3] = alpha
    paths["output"].parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(rgba).save(paths["output"], format="PNG", optimize=True)
    metadata = {"format": "fixed-person-alpha-v1", "local_only": True, "inference_device": "cpu",
                "model": "Torchvision LRASPP MobileNetV3 Large COCO_WITH_VOC_LABELS_V1",
                "weights_url": WEIGHTS_URL, "weights_sha256": weight_hash,
                "portrait_sha256": original_hash, "portrait_size": list(original_size),
                "prepared_frame_sha256": frame_hash, "mask_size": [width, height],
                "mask_sha256": sha256(paths["output"]), "face_box": [x1, y1, x2, y2],
                "opaque_face_guard": face_guard,
                "foreground_fraction": round(float((alpha == 255).mean()), 6),
                "transparent_fraction": round(float((alpha == 0).mean()), 6),
                "edge_fraction": round(float(((alpha > 0) & (alpha < 255)).mean()), 6),
                "refinement": "local GrabCut; torso contour regularized below face; 1px alpha edge",
                "motion": "fixed original contour reused for genuine audio-driven mouth frames",
                "original_unchanged": sha256(paths["portrait"]) == original_hash,
                "runtime_cache_unchanged": sha256(paths["prepared_frame"]) == frame_hash}
    paths["manifest"].parent.mkdir(parents=True, exist_ok=True)
    paths["manifest"].write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return metadata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--portrait", type=Path, default=PROJECT / "frontend/assets/teacher-portrait.jpg")
    parser.add_argument("--prepared-frame", type=Path, default=Path("D:/数字人/LiveTalking/data/avatars/teacher_photo_v1/full_imgs/00000000.png"))
    parser.add_argument("--ready", type=Path, default=Path("D:/数字人/LiveTalking/data/avatars/teacher_photo_v1/ready.json"))
    parser.add_argument("--weights", type=Path, default=Path("D:/数字人/models/segmentation") / WEIGHTS_NAME)
    parser.add_argument("--weights-sha256", default="")
    parser.add_argument("--output", type=Path, default=PROJECT / "frontend/assets/teacher-person-alpha.png")
    parser.add_argument("--manifest", type=Path, default=PROJECT / "frontend/assets/teacher-person-alpha.json")
    args = parser.parse_args()
    print(json.dumps(prepare(args), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
