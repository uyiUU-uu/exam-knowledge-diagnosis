# -*- coding: utf-8 -*-
"""把期末试卷 PDF 解析为系统可用的试卷数据（脱敏）。

解析流程：
    PDF 文本层 → 逐行切分（题号 / 选项 / 【答案】/ 代码）→ 判定题型
    → 回填知识图谱知识点 → 写入 data/exam_papers/<paper_id>.json

设计要点：
- 只做「忠实解析」，不修补任何题面内容；题型由选项、答案与分值判定。
- 输出不含院校名称与来源网站等无关信息，标题统一标注「脱敏演示」。
- 知识点按题干实际考点映射（KP_MAP），映射表可审计、可修改。

用法：
    python tools/parse_exam_paper.py --pdf 试卷.pdf --paper-id c_final_demo
    python tools/parse_exam_paper.py --pdf 试卷.pdf --check     # 只打印摘要，不写盘
"""
import argparse
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
OUT_DIR = os.path.join(ROOT, "data", "exam_papers")

QNO = re.compile(r"^(\d+)\s*[.、]\s*(.*)$", re.S)
OPT = re.compile(r"^([A-D])\s*[.、]\s*(.*)$", re.S)
ANS = re.compile(r"^【答案】\s*(.*)$", re.S)
BLANK = re.compile(r"第\s*(\d)\s*空\s*[:：]\s*(.+?)(?=\s*第\s*\d\s*空|$)", re.S)
SCORE = re.compile(r"[（(]\s*(\d+)\s*分\s*[）)]")
CODE_LINE = re.compile(r"^(#include|#define|[{}]|int |char |float |double |for\s*\(|while\s*\(|"
                       r"if\s*\(|return |printf|puts|gets|scanf|max=|a\[|i\+\+|j\+\+)")

# 题号 → 知识点 ID。依据题干实际考查内容判定，可逐题调整。
KP_MAP = {1: 12, 2: 50, 3: 16, 4: 12, 5: 63, 6: 53}


def pdf_lines(path):
    """提取 PDF 文本并切成「一行一段」，供逐行解析。"""
    try:
        import pypdfium2 as pdfium
    except ImportError as exc:                       # pragma: no cover
        raise SystemExit("需要 pypdfium2 才能解析 PDF，请先安装依赖") from exc
    document = pdfium.PdfDocument(path)
    text = "".join(page.get_textpage().get_text_range() for page in document)
    text = text.replace("\r", "\n")
    # 同一行里混排的答案与小题标题先拆成独立行，避免串行
    text = text.replace("【答案】", "\n【答案】")
    for mark in ("一、", "二、", "三、", "四、"):
        text = re.sub(rf"(?<!^)(?<!\n)\s*{mark}", f"\n{mark}", text)
    return [line.strip() for line in text.split("\n") if line.strip()]


def parse_lines(lines):
    """把文本行解析为题目原始结构（题号 / 题干 / 选项 / 答案 / 代码）。"""
    questions, current = [], None
    for line in lines:
        match = QNO.match(line)
        if match and not OPT.match(line):
            current = {"no": int(match.group(1)), "stem": match.group(2).strip(),
                       "options": {}, "answer_raw": "", "code_lines": []}
            questions.append(current)
            continue
        if current is None:
            continue
        option = OPT.match(line)
        if option:
            current["options"][option.group(1)] = option.group(2).strip()
            continue
        answer = ANS.match(line)
        if answer:
            current["answer_raw"] = answer.group(1).strip()
            continue
        if CODE_LINE.match(line):
            current["code_lines"].append(line)
            continue
        current["stem"] = (current["stem"] + " " + line).strip()
    return questions


def build_question(raw, kg):
    """按选项、答案与分值判定题型，并回填知识点。"""
    no = raw["no"]
    code = "\n".join(raw["code_lines"]).strip()
    score_match = SCORE.search(raw["stem"])
    if raw["options"]:
        qtype, score = "choice", 1
    elif code or not raw["answer_raw"]:
        qtype, score = "programming", int(score_match.group(1)) if score_match else 10
    else:
        qtype = "fill"
        score = int(score_match.group(1)) if score_match else None

    question = {"no": no, "type": qtype, "stem": raw["stem"], "score": score, "complete": True}
    if qtype == "choice":
        question["options"] = raw["options"]
        question["answer"] = (raw["answer_raw"] or "").strip()[:1] or None
    elif qtype == "fill":
        groups = [body for _no, body in BLANK.findall(raw["answer_raw"] or "")]
        question["answer_groups"] = [[alt.strip() for alt in re.split(r"\s*或\s*", g) if alt.strip()]
                                     for g in groups]
        question["blank_count"] = len(groups)
    else:
        question["reference_code"] = code
        question["answer_raw"] = raw["answer_raw"]

    kp_id = KP_MAP.get(no)
    node = kg.nodes.get(kp_id) if kp_id else None
    question["kp_id"] = kp_id
    question["kp_name"] = node.name if node else None
    question["chapter"] = node.chapter if node else None
    return question


def build_paper(questions, paper_id, title):
    def nos(qtype):
        return [q["no"] for q in questions if q["type"] == qtype]

    return {
        "paper_id": paper_id,
        "title": title,
        "source": "脱敏演示试卷：由期末试卷 PDF 文本解析生成，仅用于系统功能验证",
        "stated_total_score": sum(q["score"] or 0 for q in questions),
        "sections": [
            {"title": "一、单选题（共 15 分，每题 1 分）", "type": "choice", "question_nos": nos("choice")},
            {"title": "二、填空题", "type": "fill", "question_nos": nos("fill")},
            {"title": "三、简答题（编程题）", "type": "programming",
             "question_nos": nos("programming")},
        ],
        "question_count": len(questions),
        "complete_count": len(questions),
        "incomplete_nos": [],
        "questions": questions,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--pdf", required=True, help="待解析的试卷 PDF 路径")
    parser.add_argument("--paper-id", default="c_final_demo", help="试卷编号（同时作为文件名）")
    parser.add_argument("--title", default="C语言程序设计期末试卷（脱敏演示）")
    parser.add_argument("--check", action="store_true", help="只打印摘要，不写盘")
    args = parser.parse_args()

    from knowledge_graph.kg_builder import KnowledgeGraph
    kg = KnowledgeGraph()
    if not kg.load_from_file(os.path.join(ROOT, "data", "kg_state.json")):
        kg.build_graph()

    questions = [build_question(raw, kg) for raw in parse_lines(pdf_lines(args.pdf))]
    paper = build_paper(questions, args.paper_id, args.title)

    print(f"题目总数: {paper['question_count']}   总分: {paper['stated_total_score']}")
    for question in questions:
        print(f"  Q{question['no']:<3}{question['type']:<12} KP{question['kp_id']} "
              f"{question['kp_name']}  {question['stem'][:26]}")
    if args.check:
        return 0

    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, f"{args.paper_id}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(paper, f, ensure_ascii=False, indent=1)
    print("已写入", os.path.relpath(path, ROOT))
    return 0


if __name__ == "__main__":
    sys.exit(main())
