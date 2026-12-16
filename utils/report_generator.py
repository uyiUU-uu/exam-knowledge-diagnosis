"""
诊断报告生成模块
================================
将学生的诊断结果（掌握度、前置薄弱候选分析、学习路径、复习建议）
渲染为独立的 HTML 报告文件（内联样式、零外部依赖，可离线打开），
并保存到指定目录（默认为桌面）。

对外接口：
- build_student_report_data(...)  组装报告数据
- render_report_html(data)        渲染 HTML 字符串
- save_report(html, out_dir)      落盘，返回 (path, filename)
- generate_student_report(...)    一键生成并保存
"""

import os
import html
from datetime import datetime
from typing import Dict, List, Optional

import numpy as np

from api import SOFTWARE_NAME, SOFTWARE_VERSION
from utils.analysis import (MASTERED_THRESHOLD, WEAK_THRESHOLD, build_learning_path,
                            build_root_cause_analysis, mastery_level, mastery_scores)


# ==================== 数据组装 ====================

def _answer_stats(data_processor, student_id: int) -> Dict:
    """统计该学生的答题记录数 / 正确数 / 正确率"""
    recs = [r for r in data_processor.records if r.student_id == student_id]
    correct = sum(1 for r in recs if r.correct == 1)
    return {
        "records": len(recs),
        "correct": correct,
        "accuracy": round(correct / len(recs), 4) if recs else 0.0,
        "questions": len({r.question_id for r in recs}),
    }


def _collect_recommendations(kg, mastery_map) -> List[Dict]:
    """简化版复习建议：薄弱点 + 前置 + 建议文案"""
    weak = sorted(
        ((kp_id, m) for kp_id, m in mastery_map.items() if m < WEAK_THRESHOLD),
        key=lambda x: x[1],
    )
    out = []
    for kp_id, m in weak[:5]:
        prereqs = kg.nodes[kp_id].prerequisites
        prereq_names = [kg.get_kp_name(p) for p in prereqs]
        kp_name = kg.get_kp_name(kp_id)
        out.append({
            "kp_name": kp_name,
            "chapter": kg.nodes[kp_id].chapter,
            "mastery": round(float(m), 4),
            "suggestion": (
                f"建议先复习{'、'.join(prereq_names)}，再攻破{kp_name}" if prereqs
                else f"建议重点练习{kp_name}相关题目"
            ),
        })
    return out


def build_student_report_data(kg, model, data_processor, device,
                              student_id: int) -> Dict:
    """组装一份完整的诊断报告数据"""
    all_kp_ids = kg.get_all_kp_ids()
    mastery = model.get_student_mastery(student_id, all_kp_ids, device)
    mastery_map = mastery_scores(all_kp_ids, mastery)

    # 知识点明细
    details = []
    for kp_id in all_kp_ids:
        kp = kg.nodes[kp_id]
        m = mastery_map[kp_id]
        details.append({
            "kp_id": kp_id,
            "kp_name": kp.name,
            "chapter": kp.chapter,
            "mastery": m,
            "difficulty": kp.difficulty,
            "status": mastery_level(m),
        })
    details.sort(key=lambda d: d["mastery"], reverse=True)

    weak_kps = sorted((d for d in details if d["status"] == "薄弱"),
                      key=lambda d: d["mastery"])

    # 章节聚合
    chapter_avg = {}
    for d in details:
        ch = d["chapter"]
        chapter_avg.setdefault(ch, []).append(d["mastery"])
    chapters = [{"name": ch, "count": len(v),
                 "avg": round(float(np.mean(v)), 4)}
                for ch, v in chapter_avg.items()]

    # 前置薄弱候选分析 + 学习路径
    root_cause = build_root_cause_analysis(kg, mastery_map)
    learning_path = build_learning_path(kg, mastery_map)

    return {
        "student_id": student_id,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "answer_stats": _answer_stats(data_processor, student_id),
        "total_kp": len(all_kp_ids),
        "strong_count": sum(1 for d in details if d["status"] == "掌握"),
        "medium_count": sum(1 for d in details if d["status"] == "一般"),
        "weak_count": len(weak_kps),
        "average_mastery": round(float(np.mean(list(mastery_map.values()))), 4),
        "chapters": chapters,
        "weak_kps": weak_kps,
        "strongest_kps": details[:5],
        "root_cause": root_cause,
        "learning_path": learning_path,
        "recommendations": _collect_recommendations(kg, mastery_map),
    }


# ==================== HTML 渲染 ====================

def _pct(v: float) -> str:
    return f"{v * 100:.0f}%"


def _mastery_color(m: float) -> str:
    if m > MASTERED_THRESHOLD:
        return "#2e7d32"
    if m >= WEAK_THRESHOLD:
        return "#f9a825"
    return "#d32f2f"


def _mastery_bar(m: float, width: int = 100) -> str:
    color = _mastery_color(m)
    return (f'<div style="flex:0 0 {width}px;height:10px;background:#eceff1;'
            f'border-radius:5px;overflow:hidden;">'
            f'<div style="width:{m * 100:.0f}%;height:100%;background:{color};'
            f'border-radius:5px;"></div></div>')


def render_report_html(data: Dict) -> str:
    """渲染诊断报告 HTML（内联样式，可离线打印）"""
    def escape_values(value):
        if isinstance(value, str): return html.escape(value, quote=True)
        if isinstance(value, dict): return {k: escape_values(v) for k, v in value.items()}
        if isinstance(value, list): return [escape_values(v) for v in value]
        return value
    data = escape_values(data)
    s = data["answer_stats"]
    rc = data["root_cause"]
    lp = data["learning_path"]
    avg = data["average_mastery"]

    # 指标卡
    cards = [
        ("平均掌握度", _pct(avg), "dark"),
        ("薄弱知识点", f'{data["weak_count"]} 个', "danger"),
        ("已答题目", f'{s["records"]} 题', ""),
        ("答题正确率", _pct(s["accuracy"]), "success"),
    ]
    card_html = "".join(
        f'<div class="metric"><div class="metric-value {cls}">{v}</div>'
        f'<div class="metric-label">{label}</div></div>'
        for label, v, cls in cards)

    # 章节掌握度
    chapter_html = "".join(
        f'<div class="bar-row"><div class="bar-label" title="{c["name"]}">{c["name"]}</div>'
        f'{_mastery_bar(c["avg"], 260)}'
        f'<div class="bar-pct" style="color:{_mastery_color(c["avg"])}">{_pct(c["avg"])}'
        f'</div><div class="bar-n">{c["count"]}个</div></div>'
        for c in data["chapters"])

    # 薄弱知识点表
    if data["weak_kps"]:
        weak_rows = "".join(
            f'<tr><td>{d["kp_id"]}</td><td>{d["kp_name"]}</td>'
            f'<td>{d["chapter"]}</td>'
            f'<td><div class="bar-cell">{_mastery_bar(d["mastery"], 120)}'
            f'<span class="bar-pct" style="color:{_mastery_color(d["mastery"])}">'
            f'{_pct(d["mastery"])}</span></div></td>'
            f'<td>{d["difficulty"]:.2f}</td></tr>'
            for d in data["weak_kps"])
        weak_html = (f'<h3>二、薄弱知识点清单（{data["weak_count"]} 个）</h3>'
                     '<table><thead><tr><th>ID</th><th>知识点</th><th>章节</th>'
                     '<th>掌握度</th><th>难度</th></tr></thead>'
                     f'<tbody>{weak_rows}</tbody></table>')
    else:
        weak_html = ('<h3>二、薄弱知识点清单</h3>'
                     '<div class="empty">当前模型估计未发现薄弱知识点，可用新题复测确认。</div>')

    # 前置薄弱候选分析
    if rc["roots"]:
        root_cards = ""
        for i, r in enumerate(rc["roots"], 1):
            chains = ""
            for w in r["impacted_weak_kps"]:
                names = w.get("chain_names") or []
                arrow = "".join(
                    f'<span class="chain-node">{n}</span>'
                    f'<span class="chain-arrow">→</span>'
                    for n in names[:-1])
                chains += (f'<div class="chain-row">{arrow}'
                           f'<span class="chain-leaf">{w["kp_name"]}'
                           f'（掌握度 {_pct(w["mastery"])}）</span></div>')
            root_cards += (
                f'<div class="root-card"><div class="root-head">'
                f'<span class="root-badge">{i}</span>'
                f'<div><b>{r["kp_name"]}</b>'
                f'<div class="root-meta">{r["chapter"]} · 掌握度 '
                f'<b style="color:#d32f2f;">{_pct(r["mastery"])}</b> · '
                f'关联 {r["impact"]} 个薄弱点</div></div></div>'
                f'<div class="chain-box">{chains}</div></div>')
        root_html = (f'<h3>三、前置薄弱候选分析（{rc["root_count"]} 个候选）</h3>'
                     f'<p class="tip">共 {rc["total_weak"]} 个薄弱知识点，'
                     '候选依据前置关系与当前估计提出，需结合实际作答和新题复测验证。</p>'
                     + root_cards)
    else:
        root_html = ('<h3>三、前置薄弱候选分析</h3>'
                     '<div class="empty">暂无薄弱知识点候选。</div>')

    # 学习路径
    if lp["path"]:
        steps = ""
        for p in lp["path"]:
            is_root = p["role"].startswith("前置薄弱候选")
            steps += (f'<div class="path-step"><div class="step-circle '
                      f'{"root" if is_root else ""}">{p["step"]}</div>'
                      f'<div class="step-info"><b>{p["kp_name"]}</b>'
                      f'<div class="step-meta">{p["chapter"]} · '
                      f'掌握度 {_pct(p["mastery"])} · {p["role"]}</div></div></div>')
        path_html = (f'<h3>四、个性化学习路径（{lp["total_steps"]} 步）</h3>'
                     f'<p class="tip">严格按前置依赖排序：<b style="color:#c62828;">'
                     f'{lp["root_count"]}</b> 个前置薄弱候选需优先巩固。</p>'
                     f'<div class="path-flow">{steps}</div>')
    else:
        path_html = ('<h3>四、个性化学习路径</h3>'
                     '<div class="empty">暂无薄弱知识点，无需学习路径。</div>')

    # 复习建议
    if data["recommendations"]:
        rec_html = ('<h3>五、复习建议</h3>' + "".join(
            f'<div class="rec"><div class="rec-title">❌ {r["kp_name"]}'
            f'（掌握度 {_pct(r["mastery"])} · {r["chapter"]}）</div>'
            f'<div class="rec-body">{r["suggestion"]}</div></div>'
            for r in data["recommendations"]))
    else:
        rec_html = ('<h3>五、复习建议</h3>'
                    '<div class="empty">该学生无薄弱知识点，保持现状即可。</div>')

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<title>{SOFTWARE_NAME} {SOFTWARE_VERSION} · 诊断报告</title>
<style>
    * {{ margin:0; padding:0; box-sizing:border-box; }}
    body {{ font-family:'Microsoft YaHei',sans-serif; background:#f0f2f5; color:#333; padding:24px; }}
    .page {{ max-width:900px; margin:0 auto; background:#fff; border-radius:14px; box-shadow:0 2px 14px rgba(26,35,126,.10); overflow:hidden; }}
    .header {{ background:linear-gradient(135deg,#1a237e,#283593); color:#fff; padding:28px 34px; }}
    .header h1 {{ font-size:22px; }}
    .header .sub {{ opacity:.85; font-size:13px; margin-top:6px; }}
    .body {{ padding:30px 34px; }}
    h2 {{ color:#1a237e; font-size:17px; margin-bottom:14px; }}
    h3 {{ color:#1a237e; font-size:15px; margin:26px 0 12px; border-left:4px solid #1a237e; padding-left:10px; }}
    .metrics {{ display:grid; grid-template-columns:repeat(4,1fr); gap:14px; }}
    .metric {{ background:#f8f9fe; border:1px solid #e3e8f5; border-radius:12px; padding:16px; text-align:center; }}
    .metric-value {{ font-size:26px; font-weight:700; color:#1a237e; }}
    .metric-value.danger {{ color:#d32f2f; }}
    .metric-value.success {{ color:#2e7d32; }}
    .metric-label {{ font-size:12px; color:#888; margin-top:4px; }}
    .bar-row {{ display:flex; align-items:center; gap:12px; margin-bottom:10px; }}
    .bar-label {{ flex:0 0 130px; font-size:13px; text-align:right; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }}
    .bar-pct {{ font-size:13px; font-weight:600; min-width:46px; }}
    .bar-n {{ font-size:12px; color:#999; min-width:34px; }}
    table {{ width:100%; border-collapse:collapse; font-size:13px; }}
    th {{ background:#e8eaf6; color:#1a237e; text-align:left; padding:8px 10px; }}
    td {{ padding:8px 10px; border-bottom:1px solid #f0f0f0; }}
    .bar-cell {{ display:flex; align-items:center; gap:8px; }}
    .tip {{ font-size:13px; color:#666; margin-bottom:10px; }}
    .empty {{ background:#f5f5f5; border-radius:8px; padding:22px; text-align:center; color:#2e7d32; font-size:14px; }}
    .root-card {{ border:1px solid #ffcdd2; border-radius:10px; padding:14px 16px; margin-bottom:12px; }}
    .root-head {{ display:flex; align-items:center; gap:12px; }}
    .root-badge {{ width:28px; height:28px; border-radius:50%; background:#e53935; color:#fff; display:flex; align-items:center; justify-content:center; font-weight:700; font-size:14px; }}
    .root-meta {{ font-size:12px; color:#888; margin-top:4px; }}
    .chain-box {{ margin-top:10px; padding-left:40px; }}
    .chain-row {{ display:flex; align-items:center; gap:6px; margin-bottom:6px; flex-wrap:wrap; font-size:12px; }}
    .chain-node {{ background:#ffebee; color:#c62828; padding:2px 10px; border-radius:12px; }}
    .chain-leaf {{ background:#fff3e0; color:#e65100; padding:2px 10px; border-radius:12px; font-weight:600; }}
    .chain-arrow {{ color:#bbb; }}
    .path-flow {{ display:flex; flex-direction:column; gap:0; }}
    .path-step {{ display:flex; align-items:center; gap:14px; padding:10px 14px; background:#fafbff; border:1px solid #e8eaf6; border-radius:10px; margin-bottom:8px; }}
    .step-circle {{ width:30px; height:30px; border-radius:50%; background:#1a237e; color:#fff; display:flex; align-items:center; justify-content:center; font-weight:700; font-size:14px; flex-shrink:0; }}
    .step-circle.root {{ background:#e53935; }}
    .step-info b {{ font-size:14px; }}
    .step-meta {{ font-size:12px; color:#888; margin-top:2px; }}
    .rec {{ border:1px solid #e0e0e0; border-radius:10px; padding:12px 16px; margin-bottom:10px; }}
    .rec-title {{ font-size:14px; font-weight:600; color:#c62828; margin-bottom:6px; }}
    .rec-body {{ font-size:13px; color:#1565c0; background:#e3f2fd; padding:8px 12px; border-radius:8px; }}
    .footer {{ background:#f8f9fe; padding:16px 34px; font-size:12px; color:#999; border-top:1px solid #eee; }}
    @media print {{ body {{ background:#fff; padding:0; }} .page {{ box-shadow:none; }} }}
</style>
</head>
<body>
<div class="page">
    <div class="header">
        <h1>{SOFTWARE_NAME} {SOFTWARE_VERSION}</h1>
        <div class="sub">学生编号：{data["student_id"]}　·　生成时间：{data["generated_at"]}　·　基于知识图谱与认知诊断模型</div>
    </div>
    <div class="body">
        <h2>一、总体诊断</h2>
        <div class="metrics">{card_html}</div>

        <h3>章节掌握度分布</h3>
        {chapter_html}

        {weak_html}

        {root_html}

        {path_html}

        {rec_html}
    </div>
    <div class="footer">
        本报告由「{SOFTWARE_NAME} {SOFTWARE_VERSION}」自动生成。
        模型估计的掌握度低于 {WEAK_THRESHOLD:.0%} 为薄弱，高于 {MASTERED_THRESHOLD:.0%} 为掌握，其他为一般。
    </div>
</div>
</body>
</html>"""


# ==================== 落盘 ====================

def _default_out_dir() -> str:
    """默认输出目录：桌面（不存在时回退到用户主目录）"""
    desktop = os.path.join(os.path.expanduser("~"), "Desktop")
    if os.path.isdir(desktop):
        return desktop
    # OneDrive 重定向桌面等场景
    for cand in (os.path.join(os.path.expanduser("~"), "OneDrive", "Desktop"),
                 os.path.join(os.path.expanduser("~"), "OneDrive", "桌面")):
        if os.path.isdir(cand):
            return cand
    return os.path.expanduser("~")


def save_report(html: str, out_dir: Optional[str] = None) -> tuple:
    """将报告 HTML 落盘，返回 (文件路径, 文件名)"""
    out_dir = out_dir or _default_out_dir()
    os.makedirs(out_dir, exist_ok=True)
    filename = f"诊断报告_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.html"
    path = os.path.join(out_dir, filename)
    with open(path, "w", encoding="utf-8") as f:
        f.write(html)
    return path, filename


def generate_student_report(kg, model, data_processor, device,
                            student_id: int, out_dir: Optional[str] = None,
                            display_student_id=None, metadata=None) -> Dict:
    """一键生成诊断报告并保存，返回结果信息"""
    data = build_student_report_data(kg, model, data_processor, device, student_id)
    if display_student_id is not None:
        data['student_id'] = display_student_id
    document = render_report_html(data)
    if metadata:
        status = '待更新' if metadata.get('stale') or metadata.get('update_pending') else '已更新'
        note = (f"诊断版本 {metadata.get('version') or '未知'} · 训练时间 {metadata.get('trained_at') or '未记录'}"
                f" · 数据来源 {metadata.get('source_type') or '未记录'} · 模型{status}")
        document = document.replace('<div class="body">', '<div class="body"><p class="tip">' + html.escape(note) + '</p>', 1)
    path, filename = save_report(document, out_dir)
    return {
        "student_id": display_student_id if display_student_id is not None else student_id,
        "saved": True,
        "filename": filename,
        "path": path,
        "message": f"诊断报告已生成：{filename}",
    }
