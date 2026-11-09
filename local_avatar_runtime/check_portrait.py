"""CPU-only Windows portrait check; original photo stays local and unchanged."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path


def check(root):
    import cv2
    import numpy as np

    original = root / "assets/teacher-original.jpg"
    checkout = root / "LiveTalking"
    if not original.is_file():
        raise RuntimeError("未找到本机保存的教师原始照片，请先完成照片导入。")
    if not checkout.is_dir():
        raise RuntimeError("本地数字人源码目录尚未准备完成。")
    if original.stat().st_size > 20 * 1024 * 1024:
        raise RuntimeError("照片超过 20MB，请另存较小的副本后再检查；原件未修改。")
    image = cv2.imdecode(np.frombuffer(original.read_bytes(), dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise RuntimeError("照片无法解码，请提供有效的 JPG 照片；原件未修改。")
    original_height, original_width = image.shape[:2]
    scale = min(1.0, 720 / original_height)
    if scale < 1:
        image = cv2.resize(image, (max(1, round(original_width * scale)), 720), interpolation=cv2.INTER_AREA)
    xml_source = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
    if not xml_source.is_file():
        raise RuntimeError("OpenCV 官方人脸检测 XML 缺失，请检查隔离环境安装。")
    xml_relative = Path("data/local_prepare/haarcascade_frontalface_default.xml")
    xml_target = checkout / xml_relative
    xml_target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(xml_source, xml_target)
    previous_directory = Path.cwd()
    try:
        # OpenCV XML loading on Windows can fail with an absolute Unicode path.
        # Only the copied official detector uses this ASCII relative filename.
        os.chdir(checkout)
        detector = cv2.CascadeClassifier(xml_relative.as_posix())
        if detector.empty():
            raise RuntimeError("无法通过 ASCII 相对路径加载官方人脸检测器。")
        faces = detector.detectMultiScale(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY),
                                         scaleFactor=1.05, minNeighbors=6, minSize=(80, 80))
    finally:
        os.chdir(previous_directory)
    result = {"ok": len(faces) == 1, "local_only": True, "original_unchanged": True,
              "original_size": {"width": original_width, "height": original_height},
              "checked_size": {"width": image.shape[1], "height": image.shape[0]},
              "face_count": len(faces),
              "faces": [dict(zip(("x", "y", "width", "height"), map(int, face))) for face in faces]}
    if not result["ok"]:
        result["error"] = "需要一张清晰、正面、仅含一人的照片；本次未修改原件。"
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("D:/数字人"))
    args = parser.parse_args()
    try:
        result = check(args.root.resolve())
    except ImportError:
        result = {"ok": False, "error": "隔离环境缺少 OpenCV 或 NumPy，请等待 CPU 组件安装完成。"}
    except RuntimeError as error:
        result = {"ok": False, "error": str(error)}
    except OSError:
        result = {"ok": False, "error": "无法读取本机照片或准备检测器副本，请检查文件访问权限。"}
    except Exception:
        result = {"ok": False, "error": "本机人脸检测失败，请检查照片格式与 OpenCV 环境。"}
    print(json.dumps(result, ensure_ascii=False), file=sys.stdout if result["ok"] else sys.stderr)
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
