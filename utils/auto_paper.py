"""图谱联动自动组卷引擎。

根据学生薄弱知识点（认知诊断掌握度低的 kp）从题库中抽取针对性练习卷，
把「诊断 → 处方 → 练习」闭环打通。支持两种输入：
  1) 传入 student_id：自动调用诊断结果，取 mastery < weak_threshold 的薄弱 kp
  2) 直接传入 weak_kp_ids：手动指定知识点
组卷结果返回 question_ids（可直接推送为作业）+ 不含答案的预览题列表。
"""
from typing import Optional, List, Dict, Any
from .question_bank import get_questions, get_question_by_id

# 难度抽取优先级（针对薄弱点，由易到难阶梯推进）
_DIFF_SEQ = ["入门", "进阶", "挑战"]


def generate_paper(
    student_id: Optional[int] = None,
    mastery_details: Optional[List[Dict]] = None,
    weak_kp_ids: Optional[List[int]] = None,
    count: int = 10,
    difficulty_pref: Optional[str] = None,
    weak_threshold: float = 0.4,
    seed: Optional[int] = None,
) -> Dict[str, Any]:
    """生成针对性练习卷。

    返回结构：
    {
      "student_id", "count", "requested_count", "weak_threshold",
      "weak_kp": [{kp_id, kp_name, mastery}],
      "question_ids": [...],
      "questions": [{id, kp_id, difficulty, stem, options, error_patterns, explanation}],
      "strategy": str
    }
    """
    import random
    if seed is not None:
        random.seed(seed)

    # 1. 确定薄弱知识点（按掌握度升序，最薄弱优先）
    weak: List[Dict] = []
    if mastery_details:
        weak = [d for d in mastery_details if d.get("mastery") is not None
                and d["mastery"] < weak_threshold]
        weak.sort(key=lambda x: x["mastery"])
    elif weak_kp_ids:
        weak = [{"kp_id": int(k), "kp_name": None, "mastery": None} for k in weak_kp_ids]

    # 若未指定薄弱点但传入了诊断，取掌握度最低的若干 kp 兜底（保证有题可出）
    if not weak and mastery_details:
        weak = sorted(mastery_details, key=lambda x: x["mastery"])[: max(3, count // 3)]

    # 2. 抽题
    picked: List[str] = []
    picked_set = set()

    def try_add(qs: List[Dict]) -> bool:
        for q in qs:
            if q["id"] not in picked_set:
                picked.append(q["id"])
                picked_set.add(q["id"])
                if len(picked) >= count:
                    return True
        return False

    diff_seq = [difficulty_pref] if difficulty_pref in _DIFF_SEQ else _DIFF_SEQ

    # 2a. 先按薄弱 kp 抽（每个 kp 按难度优先级取，不足再跨 kp）
    for d in weak:
        kp = d["kp_id"]
        for diff in diff_seq:
            if try_add(get_questions(kp_id=kp, difficulty=diff)):
                break
        if len(picked) >= count:
            break

    # 2b. 不足则从全库按难度优先级补足（保持阶梯难度）
    if len(picked) < count:
        for diff in diff_seq:
            if try_add(get_questions(difficulty=diff)):
                break
    # 2c. 仍不足则不限难度全库补
    if len(picked) < count:
        try_add(get_questions())

    # 3. 组装返回（预览题不含答案；question_ids 供作业系统按 id 取答案判分）
    questions = []
    for qid in picked:
        q = get_question_by_id(qid)
        if not q:
            continue
        questions.append({
            "id": q["id"],
            "kp_id": q["kp_id"],
            "difficulty": q.get("difficulty"),
            "stem": q.get("stem"),
            "options": q.get("options"),
            "error_patterns": q.get("error_patterns"),
            "explanation": q.get("explanation"),
        })

    weak_summary = [
        {"kp_id": d["kp_id"], "kp_name": d.get("kp_name"), "mastery": d.get("mastery")}
        for d in weak[:10]
    ]

    return {
        "student_id": student_id,
        "count": len(picked),
        "requested_count": count,
        "weak_threshold": weak_threshold,
        "weak_kp": weak_summary,
        "question_ids": picked,
        "questions": questions,
        "strategy": "按薄弱知识点优先抽取（入门>进阶>挑战），不足部分由全库同难度阶梯补足",
    }


if __name__ == "__main__":
    # 自检：以学生 1 为例组 10 题
    from knowledge_graph.kg_builder import KnowledgeGraph
    import os
    kg = KnowledgeGraph()
    kg_state = os.path.join(os.path.dirname(__file__), "..", "data", "kg_state.json")
    if os.path.exists(kg_state):
        kg.load_from_file(kg_state)
    else:
        kg.build_graph()
    paper = generate_paper(weak_kp_ids=[45, 46, 47], count=10)
    print(f"组卷 {paper['count']} 题，覆盖薄弱 kp: {[w['kp_id'] for w in paper['weak_kp']]}")
    for q in paper["questions"][:3]:
        print(f"  {q['id']} [kp{q['kp_id']}][{q['difficulty']}] {str(q['stem'])[:24]}...")
