"""Recognition tests use actual rasterized and photographed templates, no network."""
import io
import json

import pytest

from grading import scan_engine as scan


@pytest.fixture(autouse=True)
def no_vision(monkeypatch):
    for key in ("TUTOR_VISION_API_KEY", "TUTOR_VISION_BASE_URL", "TUTOR_VISION_MODEL"):
        monkeypatch.delenv(key, raising=False)
    import requests
    def blocked(*args, **kwargs):
        pytest.fail("Scan tests must not make network calls")
    monkeypatch.setattr(requests, "post", blocked)


@pytest.fixture
def questions():
    return [
        {"id": "Q001", "label": "1", "type": "single_choice", "stem": "C 语言中循环的入口条件是什么？",
         "options": {"A": "条件成立", "B": "条件不成立", "C": "无条件", "D": "不确定"}, "score": 2, "answer": "A"},
        {"id": "Q002", "label": "2", "type": "judge", "stem": "数组的下标从 0 开始。", "score": 2, "answer": "T"},
        {"id": "Q003", "label": "3", "type": "programming", "stem": "编写 C 程序，求整数 1 到 n 的和。", "score": 10},
    ]


@pytest.fixture
def rendered(questions):
    pytest.importorskip("reportlab")
    pytest.importorskip("pypdfium2")
    pytest.importorskip("qrcode")
    pdf = scan.create_template("exam-test", "C 语言考后诊断测试", questions, "S001")
    return scan.render_upload(pdf, "template.pdf")[0]["png"]


def mark(png, questions, selections):
    from PIL import Image, ImageDraw
    image = Image.open(io.BytesIO(png)).convert("RGB")
    draw = ImageDraw.Draw(image)
    for entry in scan._layout(questions)[0]:
        for bubble in entry["bubbles"]:
            if bubble["label"] in selections.get(entry["question"]["id"], []):
                x, y, r = (bubble[k] * scan.SCALE for k in ("x", "y", "r"))
                draw.ellipse((x-r+1, y-r+1, x+r-1, y+r-1), fill="black")
    return scan._png(image)


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_real_template_filled_rotated_and_free_response_pending(rendered, questions, rotation):
    pytest.importorskip("cv2")
    from PIL import Image
    png = mark(rendered, questions, {"Q001": ["B"], "Q002": ["T"]})
    image = Image.open(io.BytesIO(png)).rotate(rotation, expand=True, fillcolor="white")
    result = scan.recognize_page(scan._png(image), questions, "exam-test")
    assert result["method"] == "omr"
    assert result["student_id"] == "S001"
    assert result["page_index"] == 0
    answers = {item["question_id"]: item for item in result["items"]}
    assert answers["Q001"]["answer"] == "B"
    assert answers["Q001"]["confidence"] > .9
    assert answers["Q002"]["answer"] == "T"
    assert answers["Q003"]["answer"] == ""
    assert answers["Q003"]["confidence"] == 0
    assert answers["Q003"]["warnings"]
    assert all(0 <= value <= 1 for item in result["items"] for value in item["bbox"])


def test_camera_perspective_rectified_before_reading(rendered, questions):
    cv2 = pytest.importorskip("cv2")
    import numpy as np
    png = mark(rendered, questions, {"Q001": ["C"], "Q002": ["F"]})
    image = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)
    h, w = image.shape[:2]
    matrix = cv2.getPerspectiveTransform(np.float32([[0,0],[w,0],[w,h],[0,h]]),
                                        np.float32([[120,90],[w-40,10],[w+100,h-80],[30,h+50]]))
    photo = cv2.warpPerspective(image, matrix, (w+150,h+100), borderValue=(235,235,235))
    encoded = cv2.imencode(".png", photo)[1].tobytes()
    result = scan.recognize_page(encoded, questions, "exam-test")
    assert result["method"] == "omr"
    assert [item["answer"] for item in result["items"]] == ["C", "F", ""]


def test_blank_and_multiple_marks_are_not_guessed(rendered, questions):
    pytest.importorskip("cv2")
    result = scan.recognize_page(mark(rendered, questions, {"Q001": ["A", "B"]}), questions, "exam-test")
    assert result["method"] == "omr"
    assert all(item["answer"] == "" for item in result["items"])
    assert all(item["warnings"] for item in result["items"])
    assert all(item["confidence"] < .5 for item in result["items"])


def test_multichoice_accepts_multiple_marks(questions):
    pytest.importorskip("cv2")
    questions[0]["type"] = "multi_choice"
    rendered = scan.render_upload(scan.create_template("exam-test", "多选题", questions, "S001"), "a.pdf")[0]["png"]
    result = scan.recognize_page(mark(rendered, questions, {"Q001": ["A", "D"]}), questions, "exam-test")
    assert result["items"][0]["answer"] == "AD"


def test_wrong_exam_and_changed_layout_block_omr(rendered, questions):
    pytest.importorskip("cv2")
    result = scan.recognize_page(rendered, questions, "other-exam")
    assert result["blocked"] and result["items"] == []
    questions[0]["stem"] += "新增题干"
    result = scan.recognize_page(rendered, questions, "exam-test")
    assert result["blocked"] and result["items"] == []


def test_multipage_template_recognizes_only_page_questions():
    pytest.importorskip("cv2")
    questions = [{"id": f"P{i:02}", "type": "programming", "stem": "编写循环程序。", "score": 10} for i in range(7)]
    pages = scan.render_upload(scan.create_template("exam-test", "程序设计", questions, "S002"), "exam.pdf")
    assert len(pages) >= 3
    found = []
    for index, page in enumerate(pages):
        result = scan.recognize_page(page["png"], questions, "exam-test")
        assert result["page_index"] == index
        assert result["page_count"] == len(pages)
        found.extend(item["question_id"] for item in result["items"])
    assert found == [q["id"] for q in questions]


def test_invalid_upload_and_byte_limit():
    with pytest.raises(ValueError, match="为空"):
        scan.render_upload(b"", "x.png")
    with pytest.raises(ValueError, match="20 MB"):
        scan.render_upload(b"x" * (scan.MAX_BYTES + 1), "x.png")
    with pytest.raises(ValueError):
        scan.render_upload(b"not a png", "x.png")
    with pytest.raises(ValueError):
        scan.render_upload(b"not a pdf", "x.pdf")


def test_exif_orientation_and_alpha_flattening():
    from PIL import Image
    image = Image.new("RGB", (80, 120), "white")
    exif = Image.Exif()
    exif[274] = 6
    output = io.BytesIO()
    image.save(output, format="JPEG", exif=exif)
    page = scan.render_upload(output.getvalue(), "photo.jpg")[0]
    assert (page["width"], page["height"]) == (120, 80)
    transparent = Image.new("RGBA", (10, 10), (0, 0, 0, 0))
    result = scan.render_upload(scan._png(transparent), "alpha.png")[0]
    assert Image.open(io.BytesIO(result["png"])).getpixel((0, 0)) == (255, 255, 255)


def test_pdf_page_and_pixel_caps():
    from reportlab.pdfgen import canvas
    for count, dimensions, message in [(21, (100,100), "20 页"), (1, (3000,3000), "2500 万")]:
        output = io.BytesIO()
        pdf = canvas.Canvas(output, pagesize=dimensions)
        for _ in range(count):
            pdf.drawString(10, 10, "page")
            pdf.showPage()
        pdf.save()
        with pytest.raises(ValueError, match=message):
            scan.render_upload(output.getvalue(), "x.pdf")


def test_arbitrary_page_without_provider_is_explicit_manual():
    from PIL import Image
    result = scan.recognize_page(scan._png(Image.new("RGB", (800, 1000), "white")),
                                 [{"id": "Q1", "type": "fill"}], "exam-test")
    assert result["method"] == "manual"
    assert result["items"] == []
    assert "未配置" in result["warnings"][0]


def test_vision_transcription_does_not_see_standards_or_repair_code(monkeypatch):
    source = "int main(){\n  printf([?]);\nreturn 0\n}"
    def fake_vision(pages, instruction):
        assert "TOP_SECRET_STANDARD" not in instruction
        return {"student_id": "S001", "items": [
            {"question_id": "P1", "answer": source, "confidence": .99, "bbox": [0.1,0.2,0.8,0.9]},
            {"question_id": "P1", "answer": "duplicate", "confidence": 1},
            {"question_id": "UNKNOWN", "answer": "made up", "confidence": 1}]}, ""
    monkeypatch.setattr(scan, "_vision_json", fake_vision)
    result = scan._vision_answers(b"stub", [{"id":"P1", "type":"programming", "answer":"TOP_SECRET_STANDARD"}])
    assert len(result["items"]) == 1
    assert result["items"][0]["answer"] == source
    assert result["items"][0]["confidence"] <= .4
    assert len(result["warnings"]) == 2


def test_exam_draft_missing_standards_stay_blank(monkeypatch):
    monkeypatch.setattr(scan, "_vision_json", lambda *args: ({"name": "期中测试", "questions": [
        {"id": "1", "type": "fill", "stem": "int 的含义是什么？", "score": "NaN"},
        {"id": "1", "type": "programming", "stem": "编写循环。", "test_cases": [{"input": "invented"}]}]}, ""))
    result = scan.recognize_exam([b"stub"])
    assert len(result["questions"]) == 2
    assert result["questions"][0]["id"] != result["questions"][1]["id"]
    assert all(q["answer"] == q["ref"] == "" for q in result["questions"])
    assert all(q["test_cases"] == [] for q in result["questions"])
    assert result["questions"][0]["score"] == 1
    assert result["warnings"]
