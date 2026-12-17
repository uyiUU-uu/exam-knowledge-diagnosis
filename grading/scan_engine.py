"""试卷模板生成与作答转录。识别过程只转录，从不判分。

本地 OMR 只支持本模块生成的版本化涂卡模板；非模板试卷与手写作答由教师
对照原图人工录入。图像与 PDF 依赖全部延迟导入，缺少可选依赖时系统仍可启动。
"""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import math
import os
import re
import threading
import warnings

from api import SOFTWARE_NAME, SOFTWARE_VERSION

MAX_BYTES = 20 * 1024 * 1024
MAX_PAGES = 20
MAX_PIXELS = 25_000_000
PAGE_W, PAGE_H = 595.276, 841.89
SCALE = 2.0
MARK = 24.0
_PDF_LOCK = threading.Lock()  # PDFium is not thread safe, including document close.
_TEMPLATE_LOCK = threading.Lock()
_BUBBLE_TYPES = {"choice", "single_choice", "multi_choice", "judge"}


def capability_status() -> dict:
    """识别能力自检：只检测本地涂卡/PDF/模板依赖是否就绪。"""
    def present(name):
        try:
            return importlib.util.find_spec(name) is not None
        except (ImportError, ValueError):
            return False
    omr = present("cv2") and present("numpy") and present("PIL")
    pdf = present("pypdfium2") and present("PIL")
    template = present("reportlab") and present("qrcode") and present("PIL")
    reasons = []
    if not omr:
        reasons.append("未安装本地涂卡识别依赖 opencv-python-headless/Pillow")
    if not pdf:
        reasons.append("未安装 PDF 处理依赖 pypdfium2/Pillow")
    if not template:
        reasons.append("未安装模板生成依赖 reportlab/qrcode/Pillow")
    return {"omr_available": omr, "pdf_available": pdf, "template_available": template,
            "reason": "；".join(reasons)}


def _png(image) -> bytes:
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def _pixel_limit(width, height):
    if not all(math.isfinite(v) and v > 0 for v in (width, height)):
        raise ValueError("页面尺寸无效")
    if width * height > MAX_PIXELS:
        raise ValueError("单页像素超过 2500 万，请降低扫描分辨率")


def render_upload(content: bytes, filename: str) -> list[dict]:
    """校验上传内容、按 EXIF 摆正照片，并以 144 DPI 把 PDF 逐页转图。"""
    if not content:
        raise ValueError("上传文件为空")
    if len(content) > MAX_BYTES:
        raise ValueError("单个文件最大 20 MB")
    from PIL import Image, ImageOps, UnidentifiedImageError
    suffix = os.path.splitext(filename or "")[1].lower()
    if suffix == ".pdf" or content.startswith(b"%PDF-"):
        if not content.startswith(b"%PDF-"):
            raise ValueError("文件不是有效的 PDF")
        try:
            import pypdfium2 as pdfium
        except ImportError as exc:
            raise ValueError("PDF 处理不可用，请安装 pypdfium2 或上传图片") from exc
        try:
            with _PDF_LOCK:
                document = pdfium.PdfDocument(content)
                try:
                    if not 1 <= len(document) <= MAX_PAGES:
                        raise ValueError("每个 PDF 需包含 1 至 20 页")
                    result = []
                    for index in range(len(document)):
                        page = document[index]
                        try:
                            width, height = page.get_size()
                            _pixel_limit(math.ceil(width * SCALE), math.ceil(height * SCALE))
                            bitmap = page.render(scale=SCALE)
                            try:
                                rendered = bitmap.to_pil().convert("RGB")
                                result.append({"png": _png(rendered), "width": rendered.width,
                                               "height": rendered.height})
                            finally:
                                bitmap.close()
                        finally:
                            page.close()
                    return result
                finally:
                    document.close()
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError("PDF 无法读取：文件损坏、加密或不受支持") from exc
    if suffix not in {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}:
        raise ValueError("支持 JPG、PNG、WebP、BMP、TIFF 图片和 PDF")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(content)) as image:
                _pixel_limit(*image.size)
                if getattr(image, "n_frames", 1) != 1:
                    raise ValueError("多帧图片请转换为 PDF 后上传")
                image.load()
                oriented = ImageOps.exif_transpose(image)
                if oriented.mode in {"RGBA", "LA"} or "transparency" in oriented.info:
                    rgba = oriented.convert("RGBA")
                    background = Image.new("RGBA", rgba.size, "white")
                    background.alpha_composite(rgba)
                    oriented = background.convert("RGB")
                else:
                    oriented = oriented.convert("RGB")
                return [{"png": _png(oriented), "width": oriented.width, "height": oriented.height}]
    except ValueError:
        raise
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError,
            Image.DecompressionBombWarning) as exc:
        raise ValueError("图片无法读取或分辨率过大，请重新扫描") from exc


def _wrap(text: str, width: float, size: float = 10) -> list[str]:
    """按中英文保守字宽折行，并保留 C 源码中的换行。"""
    lines = []
    for source_line in str(text).replace("\t", "    ").split("\n"):
        current, used = "", 0.0
        for char in source_line:
            unit = size if ord(char) > 255 else size * .60
            if current and used + unit > width:
                lines.append(current)
                current, used = "", 0.0
            current += char
            used += unit
        lines.append(current)
    return lines or [""]


def _options(question):
    if question.get("type") == "judge":
        return [("T", "正确"), ("F", "错误")]
    options = question.get("options") or {"A": "", "B": "", "C": "", "D": ""}
    if isinstance(options, list):
        options = {chr(65 + i): str(v) for i, v in enumerate(options)}
    if not isinstance(options, dict) or not 2 <= len(options) <= 8:
        raise ValueError("选择题需要 2 至 8 个选项")
    if any(len(str(key)) != 1 or str(key) not in "ABCDEFGH" for key in options):
        raise ValueError("选择题选项编号必须为 A 至 H")
    return [(str(key), str(options[key])) for key in sorted(options)]


def _layout(questions: list) -> list[list[dict]]:
    if not questions or len(questions) > 200:
        raise ValueError("试卷需要 1 至 200 道题目")
    pages, current, top, seen = [], [], 164.0, set()
    for question in questions:
        qid = str(question.get("id", "")).strip()
        if not qid or qid in seen:
            raise ValueError("题号不可为空或重复")
        seen.add(qid)
        typ = str(question.get("type", "short_answer"))
        stem = str(question.get("stem", question.get("content", "")))
        if len(stem) > 10000:
            raise ValueError("题干过长，请拆分为多道题")
        lines = _wrap(stem, PAGE_W - 104)
        opts = _options(question) if typ in _BUBBLE_TYPES else []
        if typ != "judge":
            for label, option in opts:
                if option:
                    lines.extend(_wrap(f"{label}. {option}", PAGE_W - 104))
        response_height = 32 if opts else (166 if typ in {"programming", "code"} else 72)
        height = 24 + 13 * len(lines) + response_height + 16
        if height > PAGE_H - 216:
            raise ValueError(f"题目 {qid} 内容过长，无法放入单页模板，请拆分题目")
        if top + height > PAGE_H - 52:
            pages.append(current)
            current, top = [], 164.0
        answer_top = top + 24 + 13 * len(lines)
        boxes = []
        for index, (label, _) in enumerate(opts):
            boxes.append({"label": label, "x": 68 + index * 57,
                          "y": answer_top + 15, "r": 6})
        current.append({"question": question, "top": top, "height": height,
                        "lines": lines, "bubbles": boxes,
                        "bbox": [48, answer_top, PAGE_W - 48, answer_top + response_height]})
        top += height
    if current:
        pages.append(current)
    if len(pages) > MAX_PAGES:
        raise ValueError("生成的模板超过 20 页，请拆分试卷")
    return pages


def _fingerprint(questions):
    # 只把影响版式的字段纳入指纹：新增评分标准不得让已打印的模板失效。
    # 选项内容会影响换行，因此也计入指纹。
    data = [{"id": str(q.get("id", "")), "type": q.get("type", "short_answer"),
             "stem": str(q.get("stem", q.get("content", ""))),
             "options": q.get("options")} for q in questions]
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]


def create_template(exam_id: str, name: str, questions: list, student_id: str = "") -> bytes:
    """生成不含答案、可打印的 A4 试卷，并带本地涂卡定位标记。"""
    if not exam_id or len(exam_id) > 100 or len(student_id) > 100:
        raise ValueError("试卷编号与学号最长 100 字符，试卷编号不能为空")
    from reportlab.pdfgen import canvas
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.lib.utils import ImageReader
    import qrcode
    pages = _layout(questions)
    fingerprint = _fingerprint(questions)
    output = io.BytesIO()
    with _TEMPLATE_LOCK:
        if "STSong-Light" not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
        pdf = canvas.Canvas(output, pagesize=(PAGE_W, PAGE_H))
        exam_title = str(name or "考试答题卷")
        pdf.setTitle(exam_title)
        for page_index, entries in enumerate(pages):
            pdf.setFillColorRGB(0, 0, 0)
            for x, y in ((MARK, MARK), (PAGE_W - MARK, MARK),
                         (PAGE_W - MARK, PAGE_H - MARK), (MARK, PAGE_H - MARK)):
                pdf.rect(x - 6, y - 6, 12, 12, stroke=0, fill=1)
            meta = {"v": 1, "x": exam_id, "p": page_index, "n": len(pages),
                    "s": student_id, "f": fingerprint}
            qr = qrcode.make(json.dumps(meta, ensure_ascii=True, separators=(",", ":")),
                             error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=5, border=4)
            pdf.drawImage(ImageReader(qr.convert("RGB")), PAGE_W - 134, PAGE_H - 128,
                          width=90, height=90)
            pdf.setFont("STSong-Light", 17)
            for i, title_line in enumerate(_wrap(exam_title, 380, 17)[:2]):
                pdf.drawString(48, PAGE_H - 57 - 22 * i, title_line)
            pdf.setFont("STSong-Light", 10)
            pdf.drawString(48, PAGE_H - 106, f"学号：{student_id or '________________'}    姓名：____________")
            pdf.setFont("STSong-Light", 9)
            pdf.drawString(48, PAGE_H - 132, "客观题请涂满圆圈；其他题请在框内作答。请勿遮挡四角定位块与二维码。")
            pdf.setStrokeColorRGB(.2, .25, .3)
            pdf.line(48, PAGE_H - 145, PAGE_W - 48, PAGE_H - 145)
            for entry in entries:
                question = entry["question"]
                top = entry["top"]
                type_label = {"choice": "单选", "single_choice": "单选", "multi_choice": "多选",
                              "judge": "判断", "fill": "填空", "short_answer": "简答",
                              "programming": "C 程序设计", "code": "C 程序设计"}.get(question.get("type"), "作答")
                pdf.setFont("STSong-Light", 11)
                label = str(question.get('label') or question['id'])
                if len(label) > 28:
                    label = label[:27] + "…"
                pdf.drawString(48, PAGE_H - top - 10,
                               f"{label}  [{type_label}]  {question.get('score', 1)} 分")
                pdf.setFont("STSong-Light", 10)
                for index, line in enumerate(entry["lines"]):
                    pdf.drawString(52, PAGE_H - top - 28 - index * 13, line)
                if entry["bubbles"]:
                    pdf.setStrokeColorRGB(0, 0, 0)
                    pdf.setLineWidth(.8)
                    for bubble in entry["bubbles"]:
                        pdf.circle(bubble["x"], PAGE_H - bubble["y"], bubble["r"], stroke=1, fill=0)
                        pdf.drawString(bubble["x"] + 11, PAGE_H - bubble["y"] - 3, bubble["label"])
                else:
                    x0, y0, x1, y1 = entry["bbox"]
                    pdf.setStrokeColorRGB(.65, .7, .75)
                    pdf.setLineWidth(.5)
                    pdf.rect(x0, PAGE_H - y1, x1 - x0, y1 - y0)
                    if question.get("type") not in {"programming", "code"}:
                        for line_y in range(int(y0) + 23, int(y1), 23):
                            pdf.line(x0 + 8, PAGE_H - line_y, x1 - 8, PAGE_H - line_y)
            pdf.setFont("STSong-Light", 8)
            pdf.setFillColorRGB(.3, .35, .4)
            pdf.drawCentredString(PAGE_W / 2, 33, f"第 {page_index + 1} / {len(pages)} 页  |  {SOFTWARE_NAME} {SOFTWARE_VERSION}")
            pdf.showPage()
        pdf.save()
    return output.getvalue()


def _aligned_template(png: bytes):
    """定位四个外围黑方块，做透视校正并用二维码判定旋转方向。"""
    import cv2
    import numpy as np
    original = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)
    if original is None:
        raise ValueError("图片无法读取")
    image = original
    max_side = max(image.shape[:2])
    factor = min(1.0, 2200 / max_side)
    if factor < 1:
        image = cv2.resize(image, None, fx=factor, fy=factor)
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
    contours = cv2.findContours(binary, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)[0]
    candidates = []
    image_area = gray.shape[0] * gray.shape[1]
    for contour in contours:
        area = cv2.contourArea(contour)
        if not image_area * .000025 < area < image_area * .003:
            continue
        perimeter = cv2.arcLength(contour, True)
        poly = cv2.approxPolyDP(contour, .055 * perimeter, True)
        x, y, w, h = cv2.boundingRect(contour)
        if len(poly) != 4 or not cv2.isContourConvex(poly) or not .55 < w / h < 1.8:
            continue
        if area / (w * h) < .68:
            continue
        mask = np.zeros_like(gray)
        cv2.drawContours(mask, [contour], -1, 255, -1)
        if cv2.mean(gray, mask=mask)[0] > 85:
            continue
        moments = cv2.moments(contour)
        if moments["m00"]:
            candidates.append([moments["m10"] / moments["m00"], moments["m01"] / moments["m00"]])
    if len(candidates) < 4:
        return None
    pts = np.array(candidates, np.float32)
    sums, diffs = pts.sum(axis=1), pts[:, 0] - pts[:, 1]
    corners = np.array([pts[sums.argmin()], pts[diffs.argmax()],
                        pts[sums.argmax()], pts[diffs.argmin()]], np.float32)
    if len(set(tuple(point) for point in corners)) < 4:
        return None
    if abs(cv2.contourArea(corners)) < image_area * .22:
        return None
    dest = np.array([[MARK, MARK], [PAGE_W - MARK, MARK],
                     [PAGE_W - MARK, PAGE_H - MARK], [MARK, PAGE_H - MARK]], np.float32) * SCALE
    detector = cv2.QRCodeDetector()
    width, height = round(PAGE_W * SCALE), round(PAGE_H * SCALE)
    for offset in range(4):
        transform = cv2.getPerspectiveTransform(np.roll(corners, offset, axis=0), dest)
        aligned = cv2.warpPerspective(image, transform, (width, height), borderValue=(255, 255, 255))
        # 二维码位于固定页眉区域，先裁切也能降低解码开销。
        crop_x, crop_y = int((PAGE_W - 145) * SCALE), int(28 * SCALE)
        crop = aligned[crop_y:int(138 * SCALE), crop_x:int((PAGE_W - 30) * SCALE)]
        value, _, _ = detector.detectAndDecode(crop)
        if not value:
            continue
        try:
            meta = json.loads(value)
        except (ValueError, TypeError):
            continue
        if isinstance(meta, dict) and meta.get("v") == 1 and {"x", "p", "n", "f"} <= meta.keys():
            # 该变换把缩小后的原图映射到标准页；对外按原图尺寸暴露逆变换。
            # 复用 OpenCV 的小矩阵求解器，避免再初始化一套 BLAS 运行时。
            invertible, inverse = cv2.invert(transform, flags=cv2.DECOMP_LU)
            if not invertible:
                continue
            inverse[:2, :] /= factor
            return aligned, meta, inverse, original.shape[1], original.shape[0]
    return None


def _original_bbox(box, inverse, width, height):
    import cv2
    import numpy as np
    x0, y0, x1, y1 = box
    points = np.array([[[x0 * SCALE, y0 * SCALE], [x1 * SCALE, y0 * SCALE],
                        [x1 * SCALE, y1 * SCALE], [x0 * SCALE, y1 * SCALE]]], np.float32)
    transformed = cv2.perspectiveTransform(points, inverse)[0]
    return [max(0.0, float(transformed[:, 0].min()) / width),
            max(0.0, float(transformed[:, 1].min()) / height),
            min(1.0, float(transformed[:, 0].max()) / width),
            min(1.0, float(transformed[:, 1].max()) / height)]


def _read_bubbles(aligned, entry):
    import cv2
    import numpy as np
    gray = cv2.cvtColor(aligned, cv2.COLOR_BGR2GRAY)
    ratios = []
    for bubble in entry["bubbles"]:
        cx, cy, radius = (bubble[key] * SCALE for key in ("x", "y", "r"))
        half = math.ceil(radius * .60)
        x, y = round(cx), round(cy)
        region = gray[y - half:y + half + 1, x - half:x + half + 1]
        yy, xx = np.ogrid[-half:half + 1, -half:half + 1]
        circle = xx * xx + yy * yy <= (radius * .60) ** 2
        ratios.append(float(np.mean(region[circle] < 135)))
    selected = [i for i, ratio in enumerate(ratios) if ratio >= .62]
    uncertain = [i for i, ratio in enumerate(ratios) if .12 < ratio < .62]
    if uncertain:
        return "", .2, ["涂卡较浅或有擦除痕迹，请对照原图确认"]
    if not selected:
        return "", 0.0, ["未检测到清晰填涂，请确认是否未作答"]
    if len(selected) > 1 and entry["question"].get("type") != "multi_choice":
        return "", .2, ["单选或判断题检测到多个填涂，需人工确认"]
    answer = "".join(entry["bubbles"][i]["label"] for i in selected)
    return answer, round(min(.99, min(ratios[i] for i in selected)), 3), []


def _manual_page_result(questions: list) -> dict:
    """非模板试卷：不具备本地识别条件，转为逐题人工录入。"""
    return {"student_id": "", "items": [{"question_id": str(q["id"]), "answer": "",
            "confidence": 0., "warnings": ["请对照原图录入本题作答"]} for q in questions],
            "warnings": ["未检测到标准涂卡模板，本页作答需人工录入；客观题建议使用系统模板作答"],
            "method": "manual"}


def recognize_page(png: bytes, questions: list, exam_id: str) -> dict:
    result = {"student_id": "", "items": [], "warnings": [], "method": "manual"}
    aligned = None
    if capability_status()["omr_available"]:
        aligned = _aligned_template(png)
    if aligned is None:
        return _manual_page_result(questions)
    image, meta, inverse, width, height = aligned
    result.update(student_id=str(meta.get("s") or "")[:100], method="omr",
                  template_exam_id=meta["x"])
    if meta["x"] != exam_id or meta["f"] != _fingerprint(questions):
        result.update(blocked=True, warnings=["试卷二维码与当前试卷或题目版本不一致，请选择对应试卷后重新上传"])
        return result
    pages = _layout(questions)
    index = meta["p"]
    if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(pages) or meta["n"] != len(pages):
        result.update(blocked=True, warnings=["试卷页码无效，请重新下载模板"])
        return result
    result.update(page_index=index, page_count=len(pages))
    free = []
    for entry in pages[index]:
        q = entry["question"]
        if entry["bubbles"]:
            answer, confidence, issue = _read_bubbles(image, entry)
        else:
            free.append(q)
            answer, confidence, issue = "", 0., ["手写作答需人工转录"]
        result["items"].append({"question_id": str(q["id"]), "answer": answer,
            "confidence": confidence, "warnings": issue, "page_index": index,
            "bbox": _original_bbox(entry["bbox"], inverse, width, height)})
    if free:
        result["warnings"].append("客观题已本地涂卡识别，手写题请对照原图人工录入")
    if not result["student_id"]:
        result["warnings"].append("未识别到学号，请确认学生身份后再批改")
    return result
