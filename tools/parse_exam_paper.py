"""将已获授权、含文本层的试卷 PDF 转为本地试卷。请人工核对题面、答案和个人信息。

格式：题号后接句点或顿号，题干中注明分值（如“（2 分）”），每题用【答案】
分隔题面与解答。单选题按 A 至 D 分行列出选项。多空题使用“第1空：… 第2空：…”。
可通过 --kp-map 提供题号到知识点编号的 JSON 对象，如 {"1": 12, "2": 50}。

    python tools/parse_exam_paper.py --pdf 试卷.pdf --check
    python tools/parse_exam_paper.py --pdf 试卷.pdf --paper-id course_01 --kp-map mapping.json
"""
import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from utils.paper_bank import PAPERS_DIR, RESULTS_DIR, TYPE_LABEL, valid_paper_id

OUT_DIR = Path(PAPERS_DIR)
QNO = re.compile(r"^(\d+)(?:\.(?!\d)|、)\s*(.*)$")
OPT = re.compile(r"^([A-D])[.、]\s*(.*)$")
ANS = re.compile(r"^【答案】\s*(.*)$")
BLANK = re.compile(r"第\s*(\d+)\s*空\s*[:：]\s*(.*?)(?=\s*第\s*\d+\s*空|$)", re.S)
SCORE = re.compile(r"[（(]\s*(\d+(?:\.\d+)?)\s*分\s*[）)]")
SECTION = re.compile(r"^[一二三四五六七八九十]+、")
CODE = re.compile(r"^(?:#\s*(?:include|define)|(?:void|int|char|float|double|long|static)\s+\w+\s*\()", re.M)


def pdf_lines(path):
    """提取文本层，以换行隔开相邻页。"""
    import pypdfium2 as pdfium
    try:
        pdf = pdfium.PdfDocument(path)
    except pdfium.PdfiumError as exc:
        raise ValueError("无法读取 PDF，请检查文件是否有效且未加密") from exc
    with pdf as document:
        pages = []
        for page in document:
            textpage = page.get_textpage()
            pages.append(textpage.get_text_bounded())
            textpage.close()
            page.close()
    text = "\n".join(pages).replace("【答案】", "\n【答案】")
    return [line.strip() for line in text.splitlines() if line.strip()]


def parse_lines(lines):
    """只把答案标记前的内容放进题面，保留题干中的代码。"""
    questions, current = [], None
    in_answer = False
    for line in lines:
        if SECTION.match(line):
            current = None
            continue
        match = QNO.match(line)
        if match:
            current = {"no": int(match[1]), "stem": match[2].strip(),
                       "options": {}, "answer_raw": ""}
            questions.append(current)
            in_answer = False
            continue
        if current is None:
            continue
        answer = ANS.match(line)
        option = OPT.match(line)
        if answer:
            in_answer = True
            current["answer_raw"] = answer[1].strip()
        elif in_answer:
            current["answer_raw"] = (current["answer_raw"] + "\n" + line).strip()
        elif option:
            current["options"][option[1]] = option[2].strip()
        else:
            current["stem"] = (current["stem"] + "\n" + line).strip()
    return questions


def build_question(raw, kg, kp_map=None):
    """缺少题面、分值或可用答案时暂停批改，未指定映射的题不归入知识点。"""
    no = raw["no"]
    stem = raw["stem"]
    answer = raw["answer_raw"].strip()
    match = SCORE.search(stem)
    score = float(match[1]) if match else None
    issues = []
    if not SCORE.sub("", stem).strip():
        issues.append("缺少题干")
    if not score:
        issues.append("未识别到有效分值")
    q = {"no": no, "stem": stem, "score": score}
    if raw["options"]:
        options = raw["options"]
        key = answer.upper()
        q.update(type="choice", options=options, answer=key)
        if len(options) < 2 or not all(options.values()) or key not in options:
            issues.append("单选题选项或答案不完整")
    elif CODE.search(answer) or "编程" in stem:
        q.update(type="programming", reference_code=answer)
        if not CODE.search(answer):
            issues.append("未识别到参考代码")
    else:
        blanks = BLANK.findall(answer)
        if blanks and [int(n) for n, _ in blanks] != list(range(1, len(blanks) + 1)):
            issues.append("空号不连续")
        bodies = [body for _, body in blanks] if blanks else [answer]
        groups = [[alt.strip() for alt in body.split("或") if alt.strip()] for body in bodies]
        q.update(type="fill", answer_groups=groups, blank_count=len(groups))
        if not all(groups):
            issues.append("缺少填空答案")
    kp_id = (kp_map or {}).get(str(no))
    if kp_id is not None and (type(kp_id) is not int or kp_id not in kg.nodes):
        raise ValueError(f"第 {no} 题的知识点编号无效")
    node = kg.nodes.get(kp_id)
    q.update(kp_id=kp_id, kp_name=node.name if node else None,
             chapter=node.chapter if node else None, complete=not issues)
    if issues:
        q["incomplete_reason"] = "、".join(issues)
    return q


def build_paper(questions, paper_id, title):
    if not questions:
        raise ValueError("未识别到题目，请检查 PDF 文本层及题号格式")
    if len({q["no"] for q in questions}) != len(questions) or any(q["no"] < 1 for q in questions):
        raise ValueError("全卷题号应为互不重复的正整数")
    sections = []
    for qtype, label in TYPE_LABEL.items():
        rows = [q for q in questions if q["type"] == qtype]
        if not rows:
            continue
        points = (f"共 {sum(q['score'] for q in rows):g} 分" if all(q["score"] for q in rows)
                  else "分值待核对")
        prefix = "一二三"[len(sections)]
        sections.append({"title": f"{prefix}、{label}题（{len(rows)} 题，{points}）",
                         "type": qtype, "question_nos": [q["no"] for q in rows]})
    incomplete = [q["no"] for q in questions if not q["complete"]]
    return {
        "paper_id": paper_id,
        "title": title,
        "source": "本地 PDF 文本解析",
        "stated_total_score": sum(q["score"] for q in questions) if all(q["score"] for q in questions) else None,
        "sections": sections,
        "question_count": len(questions),
        "complete_count": len(questions) - len(incomplete),
        "incomplete_nos": incomplete,
        "questions": questions,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="解析试卷 PDF。仅使用获授权的试卷，请自行核对并移除个人信息。")
    parser.add_argument("--pdf", required=True, help="待解析的试卷 PDF 路径")
    parser.add_argument("--paper-id", help="新试卷编号，写入时必填，不能覆盖已有试卷")
    parser.add_argument("--kp-map", type=Path, help="题号到知识点编号的 JSON 对象")
    parser.add_argument("--title", default="C语言程序设计练习卷")
    parser.add_argument("--check", action="store_true", help="只打印摘要，不写盘")
    args = parser.parse_args(argv)
    paper_id = args.paper_id or ("preview" if args.check else "")
    if not valid_paper_id(paper_id):
        parser.error("请用 --paper-id 指定新编号，只能包含字母、数字、下划线或连字符")
    path = OUT_DIR / f"{paper_id}.json"
    if not args.check and (path.exists() or (Path(RESULTS_DIR) / f"{paper_id}.jsonl").exists()):
        parser.error("该编号已有试卷或历史成绩，请使用其他编号")

    from knowledge_graph.kg_builder import KnowledgeGraph
    from utils.diagnosis_state import active_bundle
    kg = KnowledgeGraph()
    try:
        mapping = json.loads(args.kp_map.read_text(encoding="utf-8-sig")) if args.kp_map else {}
        if not isinstance(mapping, dict):
            raise ValueError("知识点映射须为 JSON 对象")
        if mapping:
            bundle = active_bundle()
            graph = bundle[0] / "kg.json" if bundle else ROOT / "data/kg_state.json"
            if graph.exists():
                if not kg.load_from_file(graph):
                    raise ValueError("当前知识图谱无效")
            else:
                kg.build_graph()
        questions = [build_question(raw, kg, mapping) for raw in parse_lines(pdf_lines(args.pdf))]
        paper = build_paper(questions, paper_id, args.title)
        if mapping.keys() - {str(q["no"]) for q in questions}:
            raise ValueError("知识点映射包含未识别的题号")
        print(f"题目总数 {paper['question_count']}，可批改 {paper['complete_count']}，"
              f"总分 {paper['stated_total_score'] or '待核对'}")
        for q in questions:
            print(f"  第 {q['no']} 题  {TYPE_LABEL[q['type']]}  {q['kp_name'] or '未关联知识点'}  "
                  f"{q['stem'][:26]}  {q.get('incomplete_reason', '')}")
        if args.check:
            return 0
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as f:
            json.dump(paper, f, ensure_ascii=False, indent=2)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print("已写入", path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
