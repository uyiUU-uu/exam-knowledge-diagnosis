"""独立试卷的题面、分值、题目映射和导入边界。"""
import json

import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

from tools import parse_exam_paper as parser
from utils import paper_bank


def test_demo_questions_match_graph_and_grading(kg, tmp_path, monkeypatch):
    monkeypatch.setattr(paper_bank, "RESULTS_DIR", tmp_path)
    paper_bank.check_demo_paper()
    paper = paper_bank.load_paper("c_foundations_v1")
    assert [q["score"] for q in paper["questions"]] == [1, 1, 1, 1, 10, 10]
    assert [q["kp_id"] for q in paper["questions"]] == [12, 50, 27, 44, 41, 53]
    for q in paper["questions"]:
        node = kg.nodes[q["kp_id"]]
        assert (q["kp_name"], q["chapter"]) == (node.name, node.chapter)
    result = paper_bank.grade(paper["paper_id"], {"1": "A", "2": "B", "3": ["20"], "4": ["4"]})
    assert result["score"]["judged_got"] == 3
    assert [kp["kp_id"] for kp in result["weak_kps"]] == [12]
    assert result["pending_nos"] == [5, 6]
    assert not list(tmp_path.iterdir())


def test_import_pdf_dynamic_scores_and_no_overwrite(tmp_path, monkeypatch):
    monkeypatch.setattr(parser, "OUT_DIR", tmp_path)
    monkeypatch.setattr(parser, "RESULTS_DIR", tmp_path)
    pdf = tmp_path / "paper.pdf"
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    doc = canvas.Canvas(str(pdf))
    doc.setFont("STSong-Light", 12)
    for i, text in enumerate(["1. 计算 5 + 2（2分）", "A. 7", "B. 3", "【答案】A",
                              "2. 计算 6 + 6（1.5分）", "【答案】12"]):
        doc.drawString(40, 730 - 18 * i, text)
    doc.save()
    args = ["--pdf", str(pdf)]
    assert parser.main([*args, "--check"]) == 0
    assert not list(tmp_path.glob("*.json"))
    with pytest.raises(SystemExit):
        parser.main(args)
    args.extend(["--paper-id", "week1"])
    assert parser.main(args) == 0
    path = tmp_path / "week1.json"
    paper = json.loads(path.read_text(encoding="utf-8"))
    assert paper["stated_total_score"] == 3.5
    assert [s["title"] for s in paper["sections"]] == ["一、单选题（1 题，共 2 分）", "二、填空题（1 题，共 1.5 分）"]
    assert paper["questions"][1]["answer_groups"] == [["12"]]
    assert all(q["kp_id"] is None for q in paper["questions"])
    assert "脱敏" not in paper["source"] + paper["title"]
    with pytest.raises(SystemExit):
        parser.main([*args, "--title", "新版"])
    assert json.loads(path.read_text(encoding="utf-8")) == paper
    (tmp_path / "week2.jsonl").touch()
    with pytest.raises(SystemExit):
        parser.main(["--pdf", str(pdf), "--paper-id", "week2"])


def test_incomplete_questions_are_not_graded(kg):
    lines = ["1. 计算余数", "A. 5", "B. 3", "【答案】A",
             "2. 计算和（2分）", "A. 2", "B. 3", "【答案】AB",
             "3. 写出结果（4分）", "int i = 1;", "【答案】第1空：1 第2空：2或二",
             "4. 编程输出 0（8分）", "【答案】", "#include <stdio.h>", "int main(void) { puts(\"0\"); }"]
    rows = [parser.build_question(raw, kg, {"1": 12}) for raw in parser.parse_lines(lines)]
    paper = parser.build_paper(rows, "paper", "测试卷")
    assert paper["incomplete_nos"] == [1, 2]
    assert paper["stated_total_score"] is None
    assert rows[0]["kp_name"] == "算术运算符"
    assert rows[2]["answer_groups"] == [["1"], ["2", "二"]]
    assert "int i = 1;" in rows[2]["stem"]
    assert "puts" in rows[3]["reference_code"] and "puts" not in rows[3]["stem"]
    with pytest.raises(ValueError):
        parser.build_paper([rows[0], rows[0]], "paper", "测试卷")
