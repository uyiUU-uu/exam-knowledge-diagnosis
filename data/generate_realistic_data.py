"""
生成真实感C语言考试答题数据
================================
数据特点：
1. 基于C语言知识图谱的65个知识点（12章节）
2. 题目知识点分布符合教学规律（基础章节高频、难点章节低频）
3. 学生能力模型：整体能力 + 章节偏科
4. 知识点前置关系传导：前置掌握好 -> 后续知识点更容易答对
5. IRT 2PL 模型生成答题对错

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
NUM_STUDENTS = 252              # 学生数
QUESTIONS_PER_STUDENT = 300     # 每人答题数
NUM_QUESTIONS = 800             # 题库总数
TARGET_RECORDS = NUM_STUDENTS * QUESTIONS_PER_STUDENT  # 75,600 条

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

RANDOM_SEED = 42


def build_knowledge_graph():
    """构建C语言知识图谱"""
    kg = KnowledgeGraph()
    kg.build_graph()
    return kg


def generate_question_bank(kg: KnowledgeGraph, num_questions: int) -> list:
    """
    生成题库：每道题涉及1-3个知识点
    知识点选择按章节权重加权采样
    题目难度 = 涉及知识点平均难度 + 随机扰动
    """
    # 按章节权重构建知识点采样池
    kp_pool = []
    for chapter, weight in CHAPTER_WEIGHTS.items():
        kp_ids = kg.get_kp_by_chapter(chapter)
        # 权重越高，该章节知识点在池中出现次数越多
        repeat = max(1, int(weight * 10))
        kp_pool.extend(kp_ids * repeat)

    questions = []
    for qid in range(1, num_questions + 1):
        # 每道题涉及1-3个知识点
        num_kp = random.choices([1, 2, 3], weights=[0.5, 0.35, 0.15])[0]
        kp_ids = random.sample(kp_pool, min(num_kp, len(kp_pool)))
        # 去重
        kp_ids = list(dict.fromkeys(kp_ids))

        # 题目难度 = 知识点平均难度 + 扰动
        difficulties = [kg.nodes[k].difficulty for k in kp_ids]
        base_diff = np.mean(difficulties)
        noise = np.random.normal(0, 0.08)
        difficulty = float(np.clip(base_diff + noise, 0.1, 0.95))

        questions.append({
            "question_id": qid,
            "kp_ids": kp_ids,
            "difficulty": difficulty,
        })

    return questions


def generate_student_profiles(kg: KnowledgeGraph, num_students: int) -> dict:
    """
    生成学生能力画像：
    - 整体能力 ability ~ N(0.5, 0.15)
    - 章节偏科 chapter_bias ~ N(0, 0.12)
    - 知识点掌握度：受前置关系传导（前置掌握好则自身掌握度提升）
    """
    chapters = kg.get_all_chapters()
    profiles = {}

    for sid in range(1, num_students + 1):
        # 整体能力
        ability = float(np.clip(np.random.normal(0.5, 0.15), 0.1, 0.9))

        # 章节偏科（有的学生擅长指针，有的擅长基础）
        chapter_bias = {ch: float(np.random.normal(0, 0.12)) for ch in chapters}

        # 各知识点掌握度初值：基于整体能力 + 章节偏科 + 难度负相关
        kp_mastery = {}
        for kp_id, kp in kg.nodes.items():
            ch_bias = chapter_bias[kp.chapter]
            # 难度越高，基础掌握度越低
            base = ability + ch_bias - kp.difficulty * 0.3
            kp_mastery[kp_id] = float(np.clip(base, 0.05, 0.95))

        # 前置关系传导：如果前置知识点掌握好，当前知识点掌握度提升
        # 迭代传播2轮
        for _ in range(2):
            for kp_id, kp in kg.nodes.items():
                if kp.prerequisites:
                    prereq_avg = np.mean([kp_mastery[p] for p in kp.prerequisites])
                    # 前置掌握度对当前的正向影响（权重0.3）
                    kp_mastery[kp_id] = float(np.clip(
                        kp_mastery[kp_id] * 0.7 + prereq_avg * 0.3,
                        0.05, 0.95
                    ))

        profiles[sid] = {
            "student_id": sid,
            "ability": ability,
            "chapter_bias": chapter_bias,
            "kp_mastery": kp_mastery,
        }

    return profiles


def generate_answer_records(kg: KnowledgeGraph, questions: list,
                            student_profiles: dict,
                            questions_per_student: int) -> pd.DataFrame:
    """
    生成答题记录
    答对概率采用 IRT 2PL 模型：
    P = 1 / (1 + exp(-(theta - b)))
    其中 theta = 学生对该题涉及知识点的平均掌握度
         b = 题目难度
    """
    records = []

    for sid, profile in student_profiles.items():
        # 每个学生从题库中随机抽取题目
        student_questions = random.sample(questions, questions_per_student)

        for q in student_questions:
            kp_ids = q["kp_ids"]
            difficulty = q["difficulty"]

            # 学生对该题涉及知识点的平均掌握度（作为能力 theta）
            theta = np.mean([profile["kp_mastery"][k] for k in kp_ids])

            # IRT 2PL: P = sigmoid(theta - difficulty)
            logit = theta - difficulty
            p_correct = 1.0 / (1.0 + np.exp(-logit * 3.5))  # 放大区分度，使模型更易学习

            # 加入随机噪声（真实考试存在粗心、蒙对等因素）
            p_correct = float(np.clip(p_correct, 0.05, 0.95))
            correct = 1 if random.random() < p_correct else 0

            records.append({
                "student_id": sid,
                "question_id": q["question_id"],
                "kp_ids": json.dumps(kp_ids),
                "correct": correct,
            })

    return pd.DataFrame(records)


def main():
    random.seed(RANDOM_SEED)
    np.random.seed(RANDOM_SEED)

    print("=" * 60)
    print("生成真实感C语言考试答题数据")
    print("=" * 60)

    # 1. 构建知识图谱
    kg = build_knowledge_graph()
    kg.print_stats()

    # 2. 生成题库
    print(f"\n[1/4] 生成题库（{NUM_QUESTIONS}道题）...")
    questions = generate_question_bank(kg, NUM_QUESTIONS)
    print(f"  题库生成完成，平均每题涉及 {np.mean([len(q['kp_ids']) for q in questions]):.2f} 个知识点")
    print(f"  题目难度分布: min={min(q['difficulty'] for q in questions):.2f}, "
          f"max={max(q['difficulty'] for q in questions):.2f}, "
          f"mean={np.mean([q['difficulty'] for q in questions]):.2f}")

    # 3. 生成学生画像
    print(f"\n[2/4] 生成学生画像（{NUM_STUDENTS}名学生）...")
    profiles = generate_student_profiles(kg, NUM_STUDENTS)
    abilities = [p["ability"] for p in profiles.values()]
    print(f"  学生能力分布: min={min(abilities):.2f}, max={max(abilities):.2f}, "
          f"mean={np.mean(abilities):.2f}")

    # 4. 生成答题记录
    print(f"\n[3/4] 生成答题记录（每人{QUESTIONS_PER_STUDENT}题，"
          f"共约{TARGET_RECORDS:,}条）...")
    df = generate_answer_records(kg, questions, profiles, QUESTIONS_PER_STUDENT)
    print(f"  实际生成记录数: {len(df):,}")

    # 统计
    acc = df["correct"].mean()
    print(f"  整体正确率: {acc:.4f}")
    print(f"  涉及学生: {df['student_id'].nunique()} 人")
    print(f"  涉及题目: {df['question_id'].nunique()} 道")

    # 5. 保存到 CSV
    output_path = os.path.join(os.path.dirname(__file__), "c_exam_data.csv")
    df.to_csv(output_path, index=False, encoding="utf-8")
    print(f"\n[4/4] 数据已保存到: {output_path}")
    print(f"  文件大小: {os.path.getsize(output_path) / 1024:.1f} KB")

    # 打印样例
    print("\n数据样例（前5行）:")
    print(df.head().to_string(index=False))

    return df


if __name__ == "__main__":
    main()
