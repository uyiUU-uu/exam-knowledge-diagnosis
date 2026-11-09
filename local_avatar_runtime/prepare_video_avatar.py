"""Prepare the owner's real local video as an independently cached MuseTalk base.

Source RGB is only cropped/resized, never generated or retouched. CPU stage
creates one genuine person matte per real forward-time frame. GPU stage uses
the installed upstream MuseTalk VAE and official jaw-mask implementation.
Nothing uploads, downloads, starts a service, or replaces the photo avatar.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import pickle
import sys
from pathlib import Path

AVATAR_ID = "teacher_video_v1"
SIZE = (540, 720)
FPS = 25
MAX_FRAMES = 282
SOURCE_CROP = (105, 365, 585, 1005)
WEIGHTS_SHA256 = "d234d4eae9d55d5f76de18b77cf0dc62c66fe5c5482758209d00f950c92bb280"


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def source_frame_indices(frame_count, source_fps, target_fps=FPS, max_frames=MAX_FRAMES):
    """Nearest real source frames, strictly forward; no reverse/bounce cycle."""
    if not 1 <= frame_count <= 5000 or not 1 <= source_fps <= 120:
        raise ValueError("Unsupported or unbounded input video")
    if not 1 <= target_fps <= 60 or not 1 <= max_frames <= MAX_FRAMES:
        raise ValueError("Invalid bounded output sampling")
    count = min(max_frames, int(math.ceil(frame_count / source_fps * target_fps)))
    return [min(frame_count - 1, int(math.floor(index * source_fps / target_fps + .5)))
            for index in range(count)]


def validate_crop(crop, source_size, target_size=SIZE):
    left, top, right, bottom = crop
    width, height = source_size
    if not (0 <= left < right <= width and 0 <= top < bottom <= height):
        raise ValueError("Fixed crop lies outside the original frame")
    if (right - left) * target_size[1] != (bottom - top) * target_size[0]:
        raise ValueError("Crop and output aspect ratio must match; no stretching")
    return list(crop)


def select_face(candidates, previous=None):
    """Select the main tracked face, not a small false detection on clothing."""
    boxes = [[int(x), int(y), int(x + w), int(y + h)] for x, y, w, h in candidates]
    if not boxes:
        return None
    if previous is None:
        return max(boxes, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))
    px, py = (previous[0] + previous[2]) / 2, (previous[1] + previous[3]) / 2
    pw = previous[2] - previous[0]
    valid = [box for box in boxes
             if abs((box[0] + box[2]) / 2 - px) <= pw * .7
             and abs((box[1] + box[3]) / 2 - py) <= pw * .7
             and .7 <= (box[2] - box[0]) / pw <= 1.4]
    if not valid:
        return None
    return min(valid, key=lambda b: abs((b[0] + b[2]) / 2 - px) +
               abs((b[1] + b[3]) / 2 - py) + abs((b[2] - b[0]) - pw))


def interpolate_face_boxes(boxes, max_gap=5):
    """Fill only bounded internal detector gaps between actual detected faces."""
    result = [list(box) if box is not None else None for box in boxes]
    missing = 0
    index = 0
    while index < len(result):
        if result[index] is not None:
            index += 1
            continue
        start = index
        while index < len(result) and result[index] is None:
            index += 1
        if start == 0 or index == len(result) or index - start > max_gap:
            raise RuntimeError("Face detector lost the owner; no completion manifest written")
        before, after = result[start - 1], result[index]
        gap = index - start
        for offset in range(gap):
            ratio = (offset + 1) / (gap + 1)
            result[start + offset] = [round(a * (1 - ratio) + b * ratio)
                                     for a, b in zip(before, after)]
        missing += gap
    return result, missing


def expanded_face_box(box, size=SIZE):
    x1, y1, x2, y2 = box
    width, height = x2 - x1, y2 - y1
    return [max(0, x1 - width // 12), max(0, y1 - height // 12),
            min(size[0], x2 + width // 12), min(size[1], y2 + height // 10)]


def cache_directory(root):
    parent = (Path(root).resolve() / "LiveTalking/data/avatars").resolve()
    cache = (parent / AVATAR_ID).resolve()
    if cache.parent != parent or cache.name != AVATAR_ID:
        raise ValueError("Invalid independent avatar cache target")
    return cache


def write_json(path, value):
    # Atomic completion records prevent a half-written profile being activated.
    temporary = path.with_suffix(path.suffix + ".new")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def write_png(path, frame, cv2):
    ok, encoded = cv2.imencode(".png", frame, [cv2.IMWRITE_PNG_COMPRESSION, 3])
    if not ok:
        raise RuntimeError("Could not encode an independent avatar cache frame")
    path.write_bytes(encoded.tobytes())


def read_png(path, cv2, np, gray=False):
    flag = cv2.IMREAD_GRAYSCALE if gray else cv2.IMREAD_COLOR
    frame = cv2.imdecode(np.frombuffer(path.read_bytes(), dtype=np.uint8), flag)
    if frame is None:
        raise RuntimeError("Invalid prepared cache image")
    return frame


def largest_component(binary, cv2, np):
    count, labels, stats, _ = cv2.connectedComponentsWithStats(binary.astype(np.uint8), 8)
    if count < 2:
        raise RuntimeError("No real person detected in source frame")
    selected = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    return (labels == selected).astype(np.uint8)


def person_alpha(image, probability, face_box, cv2, np):
    """Current-frame semantic contour + local color refinement; not static matte."""
    component = largest_component(probability >= .4, cv2, np)
    inside = cv2.distanceTransform(component, cv2.DIST_L2, 5)
    contours, _ = cv2.findContours(component, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    envelope = np.zeros_like(component)
    cv2.fillConvexPoly(envelope, cv2.convexHull(max(contours, key=cv2.contourArea)), 1)
    outside = cv2.distanceTransform(1 - envelope, cv2.DIST_L2, 5)
    labels = np.full(component.shape, cv2.GC_PR_BGD, dtype=np.uint8)
    labels[component == 1] = cv2.GC_PR_FGD
    labels[(outside > 22) & (probability < .08)] = cv2.GC_BGD
    labels[(inside > 7) & (probability > .9)] = cv2.GC_FGD
    # This particular owner clip is an upright, frontal half-body recording.
    # Its white inner shirt resembles the wall to semantic/color models. The
    # narrow real torso center beneath the detected neck is unquestionably
    # foreground; retain it, and leave envelope negatives revisable. This does
    # not synthesize pixels or fill the space between moving arms and body.
    x1, y1, x2, y2 = face_box
    fw, fh = x2 - x1, y2 - y1
    center = (x1 + x2) // 2
    body_top = min(SIZE[1], y2 + fh // 6)
    torso_seed = np.zeros_like(component)
    torso_seed[body_top:, center - fw // 3:center + fw // 3] = 1
    labels[(torso_seed == 1) & (envelope == 1)] = cv2.GC_FGD
    if not np.any(labels == cv2.GC_FGD) or not np.any(labels == cv2.GC_BGD):
        raise RuntimeError("Person matte lacks reliable foreground/background")
    cv2.grabCut(image, labels, None, np.zeros((1, 65), np.float64),
                np.zeros((1, 65), np.float64), 2, cv2.GC_INIT_WITH_MASK)
    binary = largest_component((labels == cv2.GC_FGD) | (labels == cv2.GC_PR_FGD), cv2, np)
    # Remove single-pixel tile-grout spurs connected to jacket edges, without
    # applying large smoothing that would erase the source finger silhouette.
    binary = cv2.morphologyEx(binary, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    binary = largest_component(binary, cv2, np)
    # Keep genuine central face pixels opaque through all mouth configurations.
    # This is within the actual detected face, not an enclosing box/background.
    guard = [x1 + fw // 4, y1 + fh // 3, x2 - fw // 4, y1 + fh * 4 // 5]
    if float(binary[guard[1]:guard[3], guard[0]:guard[2]].mean()) < .98:
        raise RuntimeError("Per-frame matte clips the actual central face")
    binary[guard[1]:guard[3], guard[0]:guard[2]] = 1
    ratio = float(binary.mean())
    if not .15 <= ratio <= .94:
        raise RuntimeError("Implausible person matte area")
    inside = cv2.distanceTransform(binary, cv2.DIST_L2, 5)
    outside = cv2.distanceTransform(1 - binary, cv2.DIST_L2, 5)
    alpha = cv2.GaussianBlur(binary * 255, (3, 3), .65)
    alpha[inside >= 2] = 255
    alpha[outside >= 2] = 0
    alpha[guard[1]:guard[3], guard[0]:guard[2]] = 255
    return alpha


def make_preview(cache, indices, cv2, np, alpha_directory=None, output_name="person-alpha-preview.jpg"):
    from PIL import Image, ImageDraw
    sheet = Image.new("RGB", (1080, len(indices) * 380), "#e8edf3")
    draw = ImageDraw.Draw(sheet)
    for row, index in enumerate(indices):
        image = read_png(cache / "full_imgs" / f"{index:08d}.png", cv2, np)[:, :, ::-1]
        alpha = read_png((alpha_directory or cache / "alpha") / f"{index:08d}.png", cv2, np, gray=True)
        source = Image.fromarray(image).resize((270, 360))
        matte = Image.fromarray(alpha).resize((270, 360))
        for column, background in enumerate(("checker", "dark", "light")):
            canvas = Image.new("RGB", (270, 360), "#142238" if background == "dark" else "#ffffff")
            if background == "checker":
                checker = ImageDraw.Draw(canvas)
                for y in range(0, 360, 18):
                    for x in range(0, 270, 18):
                        if (x // 18 + y // 18) % 2 == 0:
                            checker.rectangle((x, y, x + 17, y + 17), fill="#bec7d5")
            canvas.paste(source, (0, 0), matte)
            sheet.paste(canvas, (column * 360, row * 380 + 20))
            draw.text((column * 360, row * 380 + 3), f"real frame {index} / {index / FPS:.2f}s / {background}", fill="#152841")
    sheet.save(cache / output_name, quality=92)


def refine_alpha_bounds(alpha, probability, face_box, cv2, np):
    """Reject wall/grout leaked by color refinement beyond semantic silhouette.

    A narrow authentic shirt core is preserved inside the semantic person's
    envelope; expanding the *whole* hull would wrongly fill underarm spaces.
    """
    semantic = largest_component(probability >= .20, cv2, np)
    contours, _ = cv2.findContours(semantic, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    envelope = np.zeros_like(semantic)
    cv2.fillConvexPoly(envelope, cv2.convexHull(max(contours, key=cv2.contourArea)), 1)
    x1, y1, x2, y2 = face_box
    fw, fh = x2 - x1, y2 - y1
    center = (x1 + x2) // 2
    torso = np.zeros_like(semantic)
    torso[min(SIZE[1], y2 + fh // 8):, max(0, center - fw * 3 // 4):min(SIZE[0], center + fw * 3 // 4)] = 1
    semantic[(torso == 1) & (envelope == 1)] = 1
    bound = cv2.dilate(semantic, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9)))
    binary = largest_component((alpha >= 128) & (bound == 1), cv2, np)
    binary = cv2.morphologyEx(binary, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    binary = largest_component(binary, cv2, np)
    inside = cv2.distanceTransform(binary, cv2.DIST_L2, 5)
    outside = cv2.distanceTransform(1 - binary, cv2.DIST_L2, 5)
    refined = cv2.GaussianBlur(binary * 255, (3, 3), .65)
    refined[inside >= 2] = 255
    refined[outside >= 2] = 0
    guard = [x1 + fw // 4, y1 + fh // 3, x2 - fw // 4, y1 + fh * 4 // 5]
    if float((refined[guard[1]:guard[3], guard[0]:guard[2]] == 255).mean()) < .995:
        raise RuntimeError("Edge refinement would clip the owner's real mouth")
    return refined


def refine_alpha_stage(root, commit=False):
    """CPU-only QA/edge refinement after VAE, preserving previous mask files."""
    import cv2
    import numpy as np
    import torch
    from PIL import Image
    from torchvision.models.segmentation import LRASPP_MobileNet_V3_Large_Weights, lraspp_mobilenet_v3_large

    root = root.resolve()
    cache = cache_directory(root)
    cpu = json.loads((cache / "cpu_prepared.json").read_text(encoding="utf-8"))
    count = cpu["frame_count"]
    if not 1 <= count <= MAX_FRAMES:
        raise RuntimeError("Unbounded CPU profile")
    pending = cache / "ready_gpu_pending_matte_qa.json"
    if not pending.is_file() or (cache / "ready.json").exists():
        raise RuntimeError("Edge QA requires an unactivated, pending GPU-ready profile")
    weights_file = root / "models/segmentation/lraspp_mobilenet_v3_large-d234d4ea.pth"
    if sha256(weights_file) != WEIGHTS_SHA256:
        raise RuntimeError("Official local person-segmentation weight digest mismatch")
    torch.set_num_threads(2)
    weights = LRASPP_MobileNet_V3_Large_Weights.COCO_WITH_VOC_LABELS_V1
    model = lraspp_mobilenet_v3_large(weights=None, weights_backbone=None, num_classes=21).cpu().eval()
    model.load_state_dict(torch.load(weights_file, map_location="cpu", weights_only=True))
    indices = list(range(count)) if commit else [0, 30, 65, 100, 175, count - 1]
    output = cache / ("alpha_edge_refined" if commit else "alpha_edge_preview")
    output.mkdir(exist_ok=True)
    if commit and any(output.iterdir()):
        raise RuntimeError("Preserve existing partial alpha refinement; no implicit overwrite")
    hashes, transparent = [], []
    for index in indices:
        image = read_png(cache / "full_imgs" / f"{index:08d}.png", cv2, np)
        alpha = read_png(cache / "alpha" / f"{index:08d}.png", cv2, np, gray=True)
        if sha256(cache / "alpha" / f"{index:08d}.png") != cpu["alpha_sha256"][index]:
            raise RuntimeError("Existing matte integrity mismatch")
        with torch.inference_mode():
            tensor = weights.transforms()(Image.fromarray(image[:, :, ::-1])).unsqueeze(0).cpu()
            logits = model(tensor)["out"]
            logits = torch.nn.functional.interpolate(logits, size=(SIZE[1], SIZE[0]), mode="bilinear", align_corners=False)
            probability = logits.softmax(dim=1)[0, 15].cpu().numpy()
        refined = refine_alpha_bounds(alpha, probability, cpu["face_boxes"][index], cv2, np)
        target = output / f"{index:08d}.png"
        write_png(target, refined, cv2)
        hashes.append(sha256(target))
        transparent.append(float((refined == 0).mean()))
        if commit and (index + 1) % 25 == 0:
            print(f"CPU semantic edge bound QA: {index + 1}/{count}", flush=True)
    make_preview(cache, [0, 30, 65, 100, 175, count - 1], cv2, np,
                 alpha_directory=output, output_name="person-alpha-edge-preview.jpg")
    if not commit:
        print("Preview only: runtime alpha and completion marker not changed", flush=True)
        return
    expected = {f"{index:08d}.png" for index in range(count)}
    if {path.name for path in output.iterdir()} != expected:
        raise RuntimeError("Refined matte frame count mismatch")
    backup = cache / "alpha_before_edge_refinement_20261007"
    if backup.exists():
        raise RuntimeError("Previous alpha backup already exists; no overwrite")
    # Both exact resolved directories are confined beneath the independent
    # profile cache; no user source or photo-cache path is accepted here.
    if (cache / "alpha").resolve().parent != cache or output.resolve().parent != cache or backup.resolve().parent != cache:
        raise RuntimeError("Unexpected alpha staging directory")
    (cache / "alpha").rename(backup)
    output.rename(cache / "alpha")
    ready = json.loads(pending.read_text(encoding="utf-8"))
    metadata = {"alpha_sha256": hashes,
                "transparent_fraction_range": [round(min(transparent), 6), round(max(transparent), 6)],
                "alpha_refinement": "per-frame semantic edge bounds; source-specific real torso retained; previous alpha backed up",
                "completion_validated": True}
    cpu.update(metadata)
    ready.update(metadata)
    write_json(cache / "cpu_prepared.json", cpu)
    make_preview(cache, [0, 30, 65, 100, 175, count - 1], cv2, np)
    write_json(cache / "ready.json", ready)
    print(json.dumps({"ready": True, "frame_count": count, "size": list(SIZE),
                      "alpha_edge_qa": True, "original_unchanged": True}, ensure_ascii=False), flush=True)


def prepare_cpu(root, source, crop=SOURCE_CROP):
    import av
    import cv2
    import numpy as np
    import torch
    from PIL import Image
    from torchvision.models.segmentation import LRASPP_MobileNet_V3_Large_Weights, lraspp_mobilenet_v3_large

    root, source = root.resolve(), source.resolve()
    cache = cache_directory(root)
    if (cache / "ready.json").exists() or (cache / "cpu_prepared.json").exists():
        raise RuntimeError("Existing independent video cache is preserved; use --stage gpu or a separately named future profile")
    weights_file = root / "models/segmentation/lraspp_mobilenet_v3_large-d234d4ea.pth"
    if sha256(weights_file) != WEIGHTS_SHA256:
        raise RuntimeError("Official local person-segmentation weight digest mismatch")
    original_hash = sha256(source)
    torch.set_num_threads(2)
    weights = LRASPP_MobileNet_V3_Large_Weights.COCO_WITH_VOC_LABELS_V1
    if weights.meta["categories"].index("person") != 15:
        raise RuntimeError("Unexpected installed official segmentation class mapping")
    model = lraspp_mobilenet_v3_large(weights=None, weights_backbone=None, num_classes=21).cpu().eval()
    model.load_state_dict(torch.load(weights_file, map_location="cpu", weights_only=True))
    detector_file = root / "LiveTalking/data/local_prepare/haarcascade_frontalface_default.xml"
    # Python bytes-based FileStorage is not supported; the existing verified
    # bundled XML is accessed relative to the ASCII portion of the same folder.
    previous_cwd = Path.cwd()
    os.chdir(root / "LiveTalking")
    detector = cv2.CascadeClassifier("data/local_prepare/haarcascade_frontalface_default.xml")
    os.chdir(previous_cwd)
    if detector.empty() or not detector_file.is_file():
        raise RuntimeError("Existing local bundled OpenCV face detector unavailable")
    for folder in ("full_imgs", "alpha"):
        (cache / folder).mkdir(parents=True, exist_ok=True)
        if any((cache / folder).iterdir()):
            raise RuntimeError("Partial cache exists; it is preserved, not overwritten")
    raw_boxes, source_times, frame_hashes, mask_hashes, fractions = [], [], [], [], []
    with av.open(str(source)) as container:
        stream = container.streams.video[0]
        source_fps = float(stream.average_rate)
        count = int(stream.frames)
        if count == 0:
            raise RuntimeError("Source must declare a bounded frame count")
        indices = source_frame_indices(count, source_fps)
        crop = validate_crop(crop, (stream.width, stream.height))
        previous = None
        output_index = 0
        for source_index, decoded in enumerate(container.decode(stream)):
            if output_index >= len(indices):
                break
            if source_index != indices[output_index]:
                continue
            image = decoded.to_ndarray(format="bgr24")
            left, top, right, bottom = crop
            image = cv2.resize(image[top:bottom, left:right], SIZE, interpolation=cv2.INTER_AREA)
            candidates = detector.detectMultiScale(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY),
                                                   scaleFactor=1.05, minNeighbors=5, minSize=(80, 80))
            detected = select_face(candidates, previous)
            if detected is not None:
                previous = detected
            raw_boxes.append(detected)
            if previous is None:
                raise RuntimeError("No genuine face detected at start of source video")
            with torch.inference_mode():
                tensor = weights.transforms()(Image.fromarray(image[:, :, ::-1])).unsqueeze(0).cpu()
                logits = model(tensor)["out"]
                logits = torch.nn.functional.interpolate(logits, size=(SIZE[1], SIZE[0]), mode="bilinear", align_corners=False)
                probability = logits.softmax(dim=1)[0, 15].cpu().numpy()
            alpha = person_alpha(image, probability, previous, cv2, np)
            # Integrate the reviewed outer semantic bound in fresh caches.
            # refine-alpha remains a recoverable repair/QA path for drafts
            # generated before this contour leak was discovered.
            alpha = refine_alpha_bounds(alpha, probability, expanded_face_box(previous), cv2, np)
            frame_path = cache / "full_imgs" / f"{output_index:08d}.png"
            alpha_path = cache / "alpha" / f"{output_index:08d}.png"
            write_png(frame_path, image, cv2)
            write_png(alpha_path, alpha, cv2)
            frame_hashes.append(sha256(frame_path))
            mask_hashes.append(sha256(alpha_path))
            fractions.append(round(float((alpha == 0).mean()), 6))
            source_times.append(round(float(decoded.time), 6))
            output_index += 1
            if output_index % 25 == 0:
                print(f"CPU source frames and real per-frame matte: {output_index}/{len(indices)}", flush=True)
        if output_index != len(indices):
            raise RuntimeError("Source ended before the declared sampling count")
    boxes, interpolated = interpolate_face_boxes(raw_boxes)
    face_boxes = [expanded_face_box(box) for box in boxes]
    if sha256(source) != original_hash:
        raise RuntimeError("Original video changed while preparing; profile not finalized")
    manifest = {"avatar_id": AVATAR_ID, "status": "cpu-prepared-not-runtime-ready", "size": list(SIZE),
                "frame_count": len(indices), "source_fps": FPS, "original_fps": source_fps,
                "original_frame_count": count, "source_sha256": original_hash, "source_crop": crop,
                "source_indices": indices, "source_times": source_times, "face_boxes": face_boxes,
                "interpolated_face_detections": interpolated,
                "frame_sha256": frame_hashes, "alpha_sha256": mask_hashes,
                "transparent_fraction_range": [min(fractions), max(fractions)],
                "alpha_format": "per-frame-grayscale-png", "alpha_weights_sha256": WEIGHTS_SHA256,
                "alpha_refinement": "per-frame GrabCut with actual torso seed plus semantic outer edge bounds",
                "inference_device": "cpu", "original_unchanged": True, "local_only": True,
                "motion": "real source video, fixed crop, chronological forward sampling, no synthesized body motion",
                "neutral_frame": 0, "idle_policy": "freeze actual neutral source frame; never replay prerecorded speech audio",
                "attribution": ["MuseTalk", "LiveTalking", "Torchvision LRASPP MobileNetV3 Large"]}
    make_preview(cache, [0, 30, 65, 100, 175, len(indices) - 1], cv2, np)
    write_json(cache / "cpu_prepared.json", manifest)
    print(json.dumps({"cpu_prepared": True, "frame_count": len(indices), "size": list(SIZE),
                      "source_unchanged": True, "ready": False, "interpolated_face_detections": interpolated,
                      "cache": str(cache)}, ensure_ascii=False), flush=True)
    return manifest


def prepare_gpu(root, source=None):
    import cv2
    import numpy as np
    import torch
    from verified_weights import convert_resnet

    root = root.resolve()
    cache = cache_directory(root)
    if (cache / "ready.json").exists():
        raise RuntimeError("Ready cache preserved; no profile overwrite")
    manifest = json.loads((cache / "cpu_prepared.json").read_text(encoding="utf-8"))
    if manifest.get("avatar_id") != AVATAR_ID or manifest.get("size") != list(SIZE):
        raise RuntimeError("Unexpected CPU-stage geometry/profile")
    count = manifest["frame_count"]
    if not 1 <= count <= MAX_FRAMES or len(manifest["face_boxes"]) != count:
        raise RuntimeError("Unbounded or incomplete CPU cache")
    expected_names = {f"{index:08d}.png" for index in range(count)}
    for folder in ("full_imgs", "alpha"):
        if {path.name for path in (cache / folder).iterdir()} != expected_names:
            raise RuntimeError("CPU cache frame count/names mismatch")
    if source is not None and sha256(source.resolve()) != manifest["source_sha256"]:
        raise RuntimeError("Original video changed since the CPU stage")
    if not torch.cuda.is_available():
        raise RuntimeError("Isolated local CUDA unavailable")
    for name, directory in {"HF_HOME": "huggingface", "TORCH_HOME": "torch"}.items():
        os.environ[name] = str(root / "cache" / directory)
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    torch.set_num_threads(2)
    os.chdir(root / "LiveTalking")
    sys.path.insert(0, str(root / "MuseTalk"))
    sys.path.insert(0, str(root / "LiveTalking"))
    from avatars.musetalk.models.vae import VAE
    from musetalk.utils.face_parsing import FaceParsing
    from musetalk.utils.blending import get_image_prepare_material

    (cache / "mask").mkdir(exist_ok=True)
    if any((cache / "mask").iterdir()) or (cache / "latents.pt").exists():
        raise RuntimeError("Incomplete GPU-stage files preserved; no automatic overwrite")
    vae = VAE(model_path="models/sd-vae", use_float16=True)
    modern_resnet = convert_resnet(root, torch)

    class VerifiedFaceParsing(FaceParsing):
        def model_init(self):
            return super().model_init(resnet_path=str(modern_resnet))

    parsing = VerifiedFaceParsing(left_cheek_width=90, right_cheek_width=90)
    latents, mask_boxes, jaw_hashes = [], [], []
    for index, box in enumerate(manifest["face_boxes"]):
        frame_path = cache / "full_imgs" / f"{index:08d}.png"
        alpha_path = cache / "alpha" / f"{index:08d}.png"
        if sha256(frame_path) != manifest["frame_sha256"][index] or sha256(alpha_path) != manifest["alpha_sha256"][index]:
            raise RuntimeError("CPU cache integrity mismatch")
        image = read_png(frame_path, cv2, np)
        x1, y1, x2, y2 = box
        crop = cv2.resize(image[y1:y2, x1:x2], (256, 256), interpolation=cv2.INTER_LANCZOS4)
        with torch.inference_mode():
            latent = vae.get_latents_for_unet(crop).detach().cpu()
        if tuple(latent.shape) != (1, 8, 32, 32) or not torch.isfinite(latent).all():
            raise RuntimeError("MuseTalk VAE produced invalid latent")
        mask, crop_box = get_image_prepare_material(image, box, fp=parsing, mode="jaw")
        left, top, right, bottom = crop_box
        clipped = [max(0, left), max(0, top), min(SIZE[0], right), min(SIZE[1], bottom)]
        mask = mask[clipped[1] - top:clipped[3] - top, clipped[0] - left:clipped[2] - left]
        if not mask.size or not (clipped[0] <= x1 < x2 <= clipped[2] and clipped[1] <= y1 < y2 <= clipped[3]):
            raise RuntimeError("Official jaw blending mask does not contain the face")
        if mask.max() == 0:
            raise RuntimeError("Official face parsing could not isolate the mouth/jaw")
        mask_path = cache / "mask" / f"{index:08d}.png"
        write_png(mask_path, mask, cv2)
        jaw_hashes.append(sha256(mask_path))
        latents.append(latent)
        mask_boxes.append(clipped)
        if (index + 1) % 25 == 0:
            print(f"Official MuseTalk VAE/jaw cache: {index + 1}/{count}", flush=True)
    torch.save(latents, cache / "latents.pt")
    with (cache / "coords.pkl").open("wb") as output:
        pickle.dump(manifest["face_boxes"], output)
    with (cache / "mask_coords.pkl").open("wb") as output:
        pickle.dump(mask_boxes, output)
    del vae, parsing
    torch.cuda.empty_cache()
    if {path.name for path in (cache / "mask").iterdir()} != expected_names or len(latents) != count or len(mask_boxes) != count:
        raise RuntimeError("GPU cache completion count mismatch")
    if source is not None and sha256(source.resolve()) != manifest["source_sha256"]:
        raise RuntimeError("Original video changed during the GPU stage")
    ready = {**manifest, "status": "ready", "model": "MuseTalk 1.5", "face_box": manifest["face_boxes"][0],
             "frame_count": count, "source_fps": FPS, "jaw_sha256": jaw_hashes,
             "latents_sha256": sha256(cache / "latents.pt"), "inference_device": "cpu-matte-and-cuda-official-vae",
             "transport": {"layout": "rgb-alpha-side-by-side-v1", "width": SIZE[0], "height": SIZE[1]},
             "loop_start": 0, "loop_end": count - 1,
             "loop_disclosure": "forward real video repeats at the seam; no generated transitions or reverse gestures",
             "completion_validated": True}
    write_json(cache / "ready.json", ready)
    print(json.dumps({"ready": True, "avatar_id": AVATAR_ID, "frame_count": count, "size": list(SIZE),
                      "local_only": True, "original_photo_avatar_preserved": True}, ensure_ascii=False), flush=True)
    return ready


def validate_completed_cache(root, source):
    """Bounded, CPU-only full cache/source integrity check, with no media export."""
    import cv2
    import numpy as np
    import torch

    cache = cache_directory(root)
    ready_file = cache / "ready.json"
    ready = json.loads(ready_file.read_text(encoding="utf-8"))
    count = ready["frame_count"]
    if ready.get("avatar_id") != AVATAR_ID or ready.get("size") != list(SIZE) or not 1 <= count <= MAX_FRAMES:
        raise RuntimeError("Invalid ready profile")
    if sha256(source.resolve()) != ready["source_sha256"]:
        raise RuntimeError("Owner source video does not match the completed profile")
    expected = {f"{index:08d}.png" for index in range(count)}
    memory = 0
    for folder in ("full_imgs", "alpha", "mask"):
        if {path.name for path in (cache / folder).iterdir()} != expected:
            raise RuntimeError("Completed profile frame set mismatch")
    with (cache / "coords.pkl").open("rb") as input_file:
        boxes = pickle.load(input_file)
    with (cache / "mask_coords.pkl").open("rb") as input_file:
        mask_boxes = pickle.load(input_file)
    if boxes != ready["face_boxes"] or len(mask_boxes) != count:
        raise RuntimeError("Completed profile coordinates mismatch")
    for index, box in enumerate(boxes):
        image = read_png(cache / "full_imgs" / f"{index:08d}.png", cv2, np)
        alpha = read_png(cache / "alpha" / f"{index:08d}.png", cv2, np, gray=True)
        mask = read_png(cache / "mask" / f"{index:08d}.png", cv2, np, gray=True)
        if image.shape != (SIZE[1], SIZE[0], 3) or alpha.shape != (SIZE[1], SIZE[0]):
            raise RuntimeError("Completed RGB/alpha geometry mismatch")
        left, top, right, bottom = mask_boxes[index]
        if mask.shape != (bottom - top, right - left):
            raise RuntimeError("Completed jaw mask geometry mismatch")
        x1, y1, x2, y2 = box
        fw, fh = x2 - x1, y2 - y1
        guard = alpha[y1 + fh // 3:y1 + fh * 4 // 5, x1 + fw // 4:x2 - fw // 4]
        if not guard.size or float((guard == 255).mean()) < .995:
            raise RuntimeError("Completed alpha clips the owner's actual mouth")
        for folder, field in (("full_imgs", "frame_sha256"), ("alpha", "alpha_sha256"), ("mask", "jaw_sha256")):
            if sha256(cache / folder / f"{index:08d}.png") != ready[field][index]:
                raise RuntimeError("Completed media cache digest mismatch")
        # Upstream loads jaw masks into 3-channel BGR arrays.
        memory += image.nbytes + alpha.nbytes + mask.nbytes * 3
    if sha256(cache / "latents.pt") != ready["latents_sha256"]:
        raise RuntimeError("Completed VAE latent digest mismatch")
    latents = torch.load(cache / "latents.pt", map_location="cpu", weights_only=True)
    if len(latents) != count or any(tuple(item.shape) != (1, 8, 32, 32) or not torch.isfinite(item).all() for item in latents):
        raise RuntimeError("Completed VAE latents invalid")
    memory += sum(item.numel() * item.element_size() for item in latents)
    if memory > 600 * 1024 * 1024:
        raise RuntimeError("Completed decoded media cache exceeds its 600 MiB bound")
    result = {"passed": True, "local_only": True, "source_unchanged": True,
              "frame_count": count, "size": list(SIZE), "source_fps": FPS,
              "decoded_cache_bytes": memory, "decoded_cache_mib": round(memory / 1024 / 1024, 2),
              "ready_sha256": sha256(ready_file),
              "cpu_manifest_sha256": sha256(cache / "cpu_prepared.json"),
              "source_sha256": ready["source_sha256"], "neutral_frame": ready["neutral_frame"],
              "original_photo_cache_preserved": (root.resolve() / "LiveTalking/data/avatars/teacher_photo_v1/ready.json").is_file()}
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("D:/数字人"))
    parser.add_argument("--source", type=Path, default=Path("C:/Users/31553/Downloads/48870905.mp4"))
    parser.add_argument("--stage", choices=("cpu", "gpu", "refine-alpha", "validate"), required=True)
    parser.add_argument("--commit", action="store_true", help="Commit separately staged CPU edge refinement after preview QA")
    args = parser.parse_args()
    if args.stage == "cpu":
        prepare_cpu(args.root, args.source)
    elif args.stage == "gpu":
        prepare_gpu(args.root, args.source)
    elif args.stage == "refine-alpha":
        refine_alpha_stage(args.root, commit=args.commit)
    else:
        validate_completed_cache(args.root, args.source)


if __name__ == "__main__":
    main()
