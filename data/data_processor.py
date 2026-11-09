"""
数据处理模块
================================
处理学生答题记录数据，转换为模型训练格式

支持两种数据源：
1. ASSISTments公开数据集（验证模型效果用）
2. 本地Excel/CSV导入（真实考试数据）

数据格式：
  student_id: 学生编号
  question_id: 题目编号
  kp_ids: 该题涉及的知识点ID列表 [kp1, kp2, ...]
  correct: 0/1 是否答对
"""

import pandas as pd
import numpy as np
import json
from typing import List, Dict, Tuple, Optional
from dataclasses import dataclass
import random


@dataclass
class AnswerRecord:
    """单条答题记录"""
    student_id: int
    question_id: int
    kp_ids: List[int]      # 该题涉及的知识点
    correct: int           # 0=错, 1=对
    kp_scores: Optional[Dict[int, float]] = None
    event_id: Optional[str] = None


class DataProcessor:
    """答题数据处理"""

    def __init__(self, num_kp: int):
        self.num_kp = num_kp
        self.records: List[AnswerRecord] = []
        self.student_map: Dict[str, int] = {}  # 原始ID -> 内部编号
        self.question_map: Dict[str, int] = {}  # 原始ID -> 内部编号
        self._student_counter = 0
        self._question_counter = 0
        self._events = set()
        self.source_type = "unverified"

    def add_record(self, student_raw_id: str, question_raw_id: str,
                   kp_ids: List[int], correct: int,
                   kp_scores: Optional[Dict[int, float]] = None,
                   event_id: Optional[str] = None):
        """添加一条答题记录"""
        student_raw_id, question_raw_id = str(student_raw_id).strip(), str(question_raw_id).strip()
        kp_ids = list(dict.fromkeys(int(k) for k in kp_ids))
        if not student_raw_id or not question_raw_id or not kp_ids or any(k < 1 or k > self.num_kp for k in kp_ids):
            raise ValueError("学生、题目和知识点必须有效")
        if correct not in (0, 1):
            raise ValueError("对错必须为 0 或 1")
        scores = {int(k): float(v) for k, v in (kp_scores or {}).items()}
        if any(k not in kp_ids or not np.isfinite(v) or not 0 <= v <= 1 for k, v in scores.items()):
            raise ValueError("知识点评分必须对应本题且位于 0~1")
        if event_id and event_id in self._events:
            existing = next(r for r in self.records if r.event_id == event_id)
            if (self.student_map.get(student_raw_id), self.question_map.get(question_raw_id)) != (existing.student_id, existing.question_id):
                raise ValueError('同一作答事件不能对应不同学生或题目')
            if existing.correct == correct and existing.kp_scores == scores and existing.kp_ids == kp_ids:
                return False
            existing.correct, existing.kp_scores, existing.kp_ids = correct, scores, kp_ids
            return True
        if student_raw_id not in self.student_map:
            self._student_counter += 1
            self.student_map[student_raw_id] = self._student_counter
        if question_raw_id not in self.question_map:
            self._question_counter += 1
            self.question_map[question_raw_id] = self._question_counter

        self.records.append(AnswerRecord(
            student_id=self.student_map[student_raw_id],
            question_id=self.question_map[question_raw_id],
            kp_ids=kp_ids,
            correct=correct, kp_scores=scores, event_id=event_id
        ))
        if event_id:
            self._events.add(event_id)
        return True

    def load_from_csv(self, filepath: str,
                      student_col: str = "student_id",
                      question_col: str = "question_id",
                      kp_col: str = "kp_ids",
                      correct_col: str = "correct"):
        """从CSV文件加载数据"""
        df = pd.read_csv(filepath)
        for _, row in df.iterrows():
            kp_ids = json.loads(row[kp_col]) if isinstance(row[kp_col], str) else row[kp_col]
            self.add_record(
                str(row[student_col]),
                str(row[question_col]),
                list(kp_ids),
                int(row[correct_col])
            )
        print(f"从 {filepath} 加载了 {len(self.records)} 条记录")
        print(f"学生数: {len(self.student_map)}, 题目数: {len(self.question_map)}")

    def load_from_excel(self, filepath: str,
                        sheet_name: str = "Sheet1",
                        student_col: str = "学号",
                        question_col: str = "题号",
                        kp_col: str = "知识点",
                        correct_col: str = "对错"):
        """从Excel文件加载（老师导入成绩用）"""
        df = pd.read_excel(filepath, sheet_name=sheet_name)
        for _, row in df.iterrows():
            # 知识点可能是"1,2,3"格式
            kp_str = str(row[kp_col])
            kp_ids = [int(x.strip()) for x in kp_str.split(',') if x.strip()]
            # 对错可能是"对/错" 或 "1/0" 或 "✓/✗"
            correct_val = row[correct_col]
            if isinstance(correct_val, str):
                correct = 1 if correct_val in ['对', '正确', '✓', '1'] else 0
            else:
                correct = int(correct_val)

            self.add_record(
                str(row[student_col]),
                str(row[question_col]),
                kp_ids,
                correct
            )
        print(f"从 {filepath} 加载了 {len(self.records)} 条记录")

    def generate_mock_data(self, num_students: int = 50, num_questions: int = 30,
                           kp_ids: List[int] = None):
        """生成模拟数据（开发测试用）"""
        if kp_ids is None:
            kp_ids = list(range(1, self.num_kp + 1))

        # 每个学生有一个真实能力值
        student_abilities = {i: np.random.beta(2, 2) for i in range(1, num_students + 1)}

        # 每道题有一个难度
        question_difficulties = {i: np.random.beta(2, 2) for i in range(1, num_questions + 1)}

        for s in range(1, num_students + 1):
            for q in range(1, num_questions + 1):
                # 每道题涉及1-3个知识点
                num_kp_in_q = random.randint(1, 3)
                q_kps = random.sample(kp_ids, min(num_kp_in_q, len(kp_ids)))

                # 答对概率 = 学生能力 * (1 - 题目难度)
                ability = student_abilities[s]
                difficulty = question_difficulties[q]
                p_correct = ability * (1 - difficulty) + 0.1  # 加点保底
                correct = 1 if random.random() < p_correct else 0

                self.add_record(
                    f"student_{s}",
                    f"q_{q}",
                    q_kps,
                    correct
                )

        print(f"生成了 {len(self.records)} 条模拟记录")
        print(f"学生数: {len(self.student_map)}, 题目数: {len(self.question_map)}")

    def get_all_student_ids(self) -> List[int]:
        """获取所有学生内部ID"""
        return list(self.student_map.values())

    def get_all_kp_ids(self) -> List[int]:
        """获取数据中涉及的所有知识点ID"""
        kp_set = set()
        for r in self.records:
            kp_set.update(r.kp_ids)
        return sorted(kp_set)

    def build_training_data(self) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """
        构建训练数据

        返回:
            student_ids: [N] 学生ID
            kp_ids: [N, max_kp] 知识点ID（每道题的知识点列表padding到等长）
            kp_mask: [N, max_kp] mask
            labels: [N] 答题对错
            question_kp_map: [num_questions, num_kp] 题目-知识点关联矩阵
        """
        # 找到一道题涉及的最大知识点数
        max_kp_per_q = max(len(r.kp_ids) for r in self.records)

        student_ids = []
        kp_ids_list = []
        kp_masks = []
        labels = []

        for r in self.records:
            student_ids.append(r.student_id)
            # padding知识点列表
            kp_padded = r.kp_ids + [0] * (max_kp_per_q - len(r.kp_ids))
            kp_ids_list.append(kp_padded)
            mask = [1.0] * len(r.kp_ids) + [0.0] * (max_kp_per_q - len(r.kp_ids))
            kp_masks.append(mask)
            labels.append(r.correct)

        return (np.array(student_ids),
                np.array(kp_ids_list),
                np.array(kp_masks, dtype=np.float32),
                np.array(labels, dtype=np.float32),
                max_kp_per_q)

    def train_test_split(self, test_ratio: float = 0.2) -> Tuple:
        """划分训练集和测试集"""
        student_ids, kp_ids, kp_masks, labels, max_kp = self.build_training_data()

        n = len(student_ids)
        indices = list(range(n))
        random.shuffle(indices)
        split = int(n * (1 - test_ratio))

        train_idx = indices[:split]
        test_idx = indices[split:]

        return (
            (student_ids[train_idx], kp_ids[train_idx], kp_masks[train_idx], labels[train_idx]),
            (student_ids[test_idx], kp_ids[test_idx], kp_masks[test_idx], labels[test_idx]),
            max_kp
        )

    def train_val_test_split(self, val_ratio=0.15, test_ratio=0.15, seed=42):
        """Independent known-student splits; repeated student/question pairs stay together.

        One pair per student is reserved for training. Cold-start students need a
        separate evaluation protocol and are never silently treated as trained.
        """
        if not (0 < val_ratio < 1 and 0 < test_ratio < 1 and val_ratio + test_ratio < 1):
            raise ValueError("验证和测试比例无效")
        from collections import defaultdict
        groups, by_student = defaultdict(list), defaultdict(list)
        for i, r in enumerate(self.records):
            groups[(r.student_id, r.question_id)].append(i)
        for key in groups:
            by_student[key[0]].append(key)
        rng = random.Random(seed)
        reserved = set()
        for keys in by_student.values():
            rng.shuffle(keys)
            reserved.add(keys[0])
        remaining = [key for key in groups if key not in reserved]
        rng.shuffle(remaining)
        if len(remaining) < 2:
            raise ValueError("独立评估至少需要两个可留出的学生/题目组合，请增加答题数据")
        n_test = min(max(1, int(len(groups) * test_ratio)), len(remaining) - 1)
        n_val = min(max(1, int(len(groups) * val_ratio)), len(remaining) - n_test)
        key_sets = [reserved | set(remaining[n_test + n_val:]),
                    set(remaining[n_test:n_test + n_val]), set(remaining[:n_test])]
        sid, kps, masks, labels, max_kp = self.build_training_data()
        qids = np.asarray([r.question_id for r in self.records], dtype=np.int64)
        targets, target_masks = np.zeros_like(masks), np.zeros_like(masks)
        for i, r in enumerate(self.records):
            for j, kp in enumerate(r.kp_ids):
                if kp in (r.kp_scores or {}):
                    targets[i, j], target_masks[i, j] = r.kp_scores[kp], 1.0
        arrays = (sid, kps, masks, labels, qids, targets, target_masks)
        splits = []
        for keys in key_sets:
            ids = np.asarray([i for key in sorted(keys) for i in groups[key]], dtype=np.int64)
            splits.append(tuple(a[ids] for a in arrays))
        return (*splits, max_kp)

    def to_dict(self):
        from dataclasses import asdict
        return {"schema_version": 2, "num_kp": self.num_kp,
                "student_map": self.student_map, "question_map": self.question_map,
                "source_type": self.source_type, "records": [asdict(r) for r in self.records]}

    @classmethod
    def from_dict(cls, payload):
        proc = cls(int(payload["num_kp"]))
        proc.student_map = {str(k): int(v) for k, v in payload["student_map"].items()}
        proc.question_map = {str(k): int(v) for k, v in payload["question_map"].items()}
        for mapping in (proc.student_map, proc.question_map):
            if any(not key.strip() for key in mapping) or sorted(mapping.values()) != list(range(1, len(mapping) + 1)):
                raise ValueError('映射必须使用唯一连续的正整数编号')
        proc._student_counter = max(proc.student_map.values(), default=0)
        proc._question_counter = max(proc.question_map.values(), default=0)
        proc.source_type = payload.get("source_type", "unverified")
        valid_students, valid_questions = set(proc.student_map.values()), set(proc.question_map.values())
        for raw in payload["records"]:
            r = dict(raw)
            r["kp_scores"] = {int(k): float(v) for k, v in (r.get("kp_scores") or {}).items()}
            if r['student_id'] not in valid_students or r['question_id'] not in valid_questions:
                raise ValueError('答题记录引用未知学生或题目')
            if not r['kp_ids'] or any(k < 1 or k > proc.num_kp for k in r['kp_ids']) or len(set(r['kp_ids'])) != len(r['kp_ids']):
                raise ValueError('答题记录知识点无效')
            if r['correct'] not in (0, 1) or any(k not in r['kp_ids'] or not np.isfinite(v) or not 0 <= v <= 1 for k, v in r['kp_scores'].items()):
                raise ValueError('答题结果或知识点评分无效')
            if r.get('event_id') in proc._events:
                raise ValueError('作答事件重复')
            proc.records.append(AnswerRecord(**r))
            if r.get("event_id"):
                proc._events.add(r["event_id"])
        return proc


if __name__ == "__main__":
    import sys
    sys.path.append('..')
    from knowledge_graph.kg_builder import KnowledgeGraph

    kg = KnowledgeGraph()
    kg.build_graph()

    dp = DataProcessor(num_kp=len(kg.nodes))
    dp.generate_mock_data(num_students=50, num_questions=30, kp_ids=kg.get_all_kp_ids())

    train, test, max_kp = dp.train_test_split()
    print(f"\n训练集: {len(train[0])} 条")
    print(f"测试集: {len(test[0])} 条")
    print(f"每题最多知识点数: {max_kp}")
    print(f"涉及学生: {len(dp.get_all_student_ids())} 人")
    print(f"涉及知识点: {len(dp.get_all_kp_ids())} 个")
