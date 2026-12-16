"""
生成脱敏演示用 C 语言答题数据
================================
用途：为「基于知识图谱的考后薄弱知识点定位系统」提供可公开演示的成绩数据。
数据全部由模型合成，不含任何真实学生姓名、学号、班级与院校信息。

数据特点：
1. 知识点取自本项目知识图谱的 65 个知识点（12 章）；
2. 学生能力分为 5 个层次（学困 / 中下 / 中等 / 中上 / 优秀），层次间区分明显；
3. 每名学生有 2~3 个偏科章节，使薄弱知识点分布不同，便于演示个性化诊断；
4. 知识点前置关系传导：前置掌握好，则后续知识点更容易答对；
5. 采用 IRT 2PL 模型生成答对概率：P = sigmoid(a × (theta - b))。

输出：c_exam_data.csv
字段：student_id, question_id, kp_ids, correct
"""

import os
import sys
import random
import json
import numpy as np
import pandas as pd

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from knowledge_graph.kg_builder import KnowledgeGraph


# ==================== 参数配置 ====================
NUM_STUDENTS = 120              # 演示班级学生数
NUM_QUESTIONS = 80              # 期末试卷题量
QUESTIONS_PER_STUDENT = NUM_QUESTIONS   # 期末统考：每人作答同一份试卷
TARGET_RECORDS = NUM_STUDENTS * QUESTIONS_PER_STUDENT

# 各章节题目出现权重（基础章节权重高，难点章节权重低，符合教学规律）
CHAPTER_WEIGHTS = {
    "C语言基础入门": 1.2,
    "基本数据类型": 1.3,
    "运算符与表达式": 1.2,
    "输入输出": 1.0,
    "控制结构": 1.3,
    "函数": 1.2,
    "数组": 1.1,
    "指针": 1.0,          # C语言核心，难度高但必须考
    "字符串": 0.9,
    "结构体与共用体": 0.9,
    "文件操作": 0.7,
    "预处理与高级特性": 0.6,
}

# 学生能力层次：均值、层次内标准差、层次占比
ABILITY_LEVELS = [
    (0.30, 0.06, 0.12),   # 学困
    (0.45, 0.05, 0.22),   # 中下
    (0.60, 0.05, 0.32),   # 中等
    (0.75, 0.05, 0.22),   # 中上
    (0.88, 0.05, 0.12),   # 优秀
]

IRT_DISCRIMINATION = 3.0        # 区分度：越大，能力差异越明显
CHAPTER_BIAS_SIGMA = 0.18       # 章节偏科强度

RANDOM_SEED = 42


def build_knowledge_graph():
    """构建C语言知识图谱"""
    kg = KnowledgeGraph()
    kg.build_graph()
    return kg


def generate_question_bank(kg: KnowledgeGraph, num_questions: int) -> list:
    """生成题库：每题涉及 1~3 个知识点，题目难度取知识点平均难度加扰动。"""
    kp_pool = []
    for chapter, weight in CHAPTER_WEIGHTS.items():
        kp_ids = kg.get_kp_by_chapter(chapter)
        repeat = max(1, int(weight * 10))
        kp_pool.extend(kp_ids * repeat)

    questions = []
    for qid in range(1, num_questions + 1):
        num_kp = random.choices([1, 2, 3], weights=[0.5, 0.35, 0.15])[0]
        kp_ids = list(dict.fromkeys(random.sample(kp_pool, min(num_kp, len(kp_pool)))))
        base_diff = np.mean([kg.nodes[k].difficulty for k in kp_ids])
        difficulty = float(np.clip(base_diff + np.random.normal(0, 0.08), 0.1, 0.95))
        questions.append({"question_id": qid, "kp_ids": kp_ids, "difficulty": difficulty})
    return questions


def generate_student_profiles(kg: KnowledgeGraph, num_students: int) -> dict:
    """
    生成学生能力画像：
    - 整体能力按 5 个层次抽样，层次间差异明显；
    - 每人随机 2~3 个偏科章节，形成不同的薄弱知识点组合；
    - 知识点掌握度受难度与前置关系影响。
    """
    chapters = kg.get_all_chapters()
    means = [level[0] for level in ABILITY_LEVELS]
    sigmas = [level[1] for level in ABILITY_LEVELS]
    weights = [level[2] for level in ABILITY_LEVELS]
    profiles = {}

    for sid in range(1, num_students + 1):
        level = random.choices(range(len(means)), weights=weights)[0]
        ability = float(np.clip(np.random.normal(means[level], sigmas[level]), 0.05, 0.98))

        # 章节偏科：多数章节接近整体能力，2~3 个章节明显偏移（正向或负向）
        weak_chapters = set(random.sample(chapters, random.choice([2, 3])))
        chapter_bias = {}
        for chapter in chapters:
            if chapter in weak_chapters:
                chapter_bias[chapter] = float(np.random.normal(-0.22, 0.05))
            else:
                chapter_bias[chapter] = float(np.random.normal(0, 0.05))

        kp_mastery = {}
        for kp_id, kp in kg.nodes.items():
            base = ability + chapter_bias[kp.chapter] - kp.difficulty * 0.25
            kp_mastery[kp_id] = float(np.clip(base, 0.05, 0.97))

        # 前置关系传导：前置掌握好则当前知识点掌握度提升，迭代 2 轮
        for _ in range(2):
            for kp_id, kp in kg.nodes.items():
                if kp.prerequisites:
                    prereq_avg = np.mean([kp_mastery[p] for p in kp.prerequisites])
                    kp_mastery[kp_id] = float(np.clip(kp_mastery[kp_id] * 0.7 + prereq_avg * 0.3, 0.05, 0.97))

        profiles[sid] = {"student_id": sid, "level": level, "ability": ability,
                         "weak_chapters": sorted(weak_chapters), "kp_mastery": kp_mastery}
    return profiles


def generate_answer_records(kg: KnowledgeGraph, questions: list,
                            student_profiles: dict, questions_per_student: int) -> pd.DataFrame:
    """按 IRT 2PL 生成答题记录：P = sigmoid(a × (theta - b))。"""
    records = []
    for sid, profile in student_profiles.items():
        student_questions = (questions if questions_per_student >= len(questions)
                             else random.sample(questions, questions_per_student))
        for q in student_questions:
            theta = float(np.mean([profile["kp_mastery"][k] for k in q["kp_ids"]]))
            logit = IRT_DISCRIMINATION * (theta - q["difficulty"])
            p_correct = float(np.clip(1.0 / (1.0 + np.exp(-logit)), 0.05, 0.95))
            records.append({
                "student_id": sid,
                "question_id": q["question_id"],
                "kp_ids": json.dumps(q["kp_ids"]),
                "correct": 1 if random.random() < p_correct else 0,
            })
    return pd.DataFrame(records)


def main():
    random.seed(RANDOM_SEED)
    np.random.seed(RANDOM_SEED)

    print("=" * 60)
    print("生成脱敏演示用 C 语言答题数据（无真实学生信息）")
    print("=" * 60)

    kg = build_knowledge_graph()
    kg.print_stats()

    print(f"\n[1/4] 生成题库（{NUM_QUESTIONS} 道题）...")
    questions = generate_question_bank(kg, NUM_QUESTIONS)
    print(f"  平均每题涉及 {np.mean([len(q['kp_ids']) for q in questions]):.2f} 个知识点")
    print(f"  难度分布 min={min(q['difficulty'] for q in questions):.2f}, "
          f"max={max(q['difficulty'] for q in questions):.2f}, "
          f"mean={np.mean([q['difficulty'] for q in questions]):.2f}")

    print(f"\n[2/4] 生成学生画像（{NUM_STUDENTS} 名学生）...")
    profiles = generate_student_profiles(kg, NUM_STUDENTS)
    abilities = [p["ability"] for p in profiles.values()]
    print(f"  能力分布 min={min(abilities):.2f}, max={max(abilities):.2f}, mean={np.mean(abilities):.2f}")

    print(f"\n[3/4] 生成答题记录（共约 {TARGET_RECORDS:,} 条）...")
    df = generate_answer_records(kg, questions, profiles, QUESTIONS_PER_STUDENT)
    per_student = df.groupby("student_id")["correct"].mean()
    print(f"  整体正确率: {df['correct'].mean():.4f}")
    print(f"  个人正确率 min={per_student.min():.3f}, max={per_student.max():.3f}, "
          f"std={per_student.std():.3f}")

    output_path = os.path.join(os.path.dirname(__file__), "c_exam_data.csv")
    df.to_csv(output_path, index=False, encoding="utf-8")
    print(f"\n[4/4] 数据已保存到: {output_path}")
    print(f"  文件大小: {os.path.getsize(output_path) / 1024:.1f} KB")
    print(df.head().to_string(index=False))
    return df


if __name__ == "__main__":
    main()
