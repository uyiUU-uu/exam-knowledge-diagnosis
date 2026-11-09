"""
学习进度数据引擎
================================
「A5 进度数据」+「C1 进步曲线」+「B3 错题本」的数据层。

三类数据（JSON 持久化于 data/progress_data.json）：
1. records      做题记录（题号、对错、用时、时间戳、涉及知识点）
2. study_time   学习时长（按 学生×日期 累计秒数，由做题用时自动累计）
3. snapshots    诊断快照（每次生成处方/诊断时留档一份掌握度）

对外接口（模块级单例 tracker）：
- tracker.add_practice(sid, qid, kp_ids, correct, duration_sec)  记录一次做题
- tracker.add_snapshot(sid, mastery_map)                          留档诊断快照
- tracker.get_progress(sid)          → 时长 / 正确率 / 掌握度三条趋势序列
- tracker.get_wrongbook(sid)         → 错题本（关联题库的解析与错因）

说明：单机演示场景，采用整文件读写持久化，不做并发控制。
"""

import json
import os
import sys
import threading
from datetime import datetime
from typing import Dict, List, Optional
from fastapi import HTTPException

# 与 server.py 保持一致：把项目根目录加入 sys.path，保证 from utils.xxx import 可用
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_DATA_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")


class ProgressTracker:
    """学习进度追踪（做题记录 / 学习时长 / 诊断快照）"""

    def __init__(self, data_dir: str):
        os.makedirs(data_dir, exist_ok=True)
        self.filepath = os.path.join(data_dir, "progress_data.json")
        self._lock = threading.RLock()
        self.data = self._load()

    # ---------- 持久化 ----------

    def _load(self) -> Dict:
        if os.path.exists(self.filepath):
            try:
                with open(self.filepath, "r", encoding="utf-8") as f:
                    return json.load(f)
            except (json.JSONDecodeError, OSError):
                pass
        return {"records": [], "study_time": {}, "snapshots": []}

    def _save(self):
        with self._lock:
            tmp = self.filepath + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.filepath)

    # ---------- 写入 ----------

    def add_practice(self, student_id: int, question_id: str, kp_ids: List[int],
                     correct: bool, duration_sec: float = 0, student_answer: Optional[str] = None,
                     submission_id: Optional[str] = None):
        """记录一次做题：落 records + 自动累计当日学习时长"""
        with self._lock:
            return self._add_practice_locked(student_id, question_id, kp_ids, correct, duration_sec, student_answer, submission_id)

    def _add_practice_locked(self, student_id: int, question_id: str, kp_ids: List[int],
                             correct: bool, duration_sec: float = 0, student_answer: Optional[str] = None,
                             submission_id: Optional[str] = None):
        if submission_id is not None:
            if not isinstance(submission_id, str) or not submission_id.strip() or len(submission_id) > 160:
                raise HTTPException(422, "提交标识必须是有效的短字符串")
            existing = next((record for record in self.data["records"]
                             if str(record["student_id"]) == str(student_id) and record.get("submission_id") == submission_id), None)
            if existing:
                if str(existing["question_id"]) != str(question_id) or existing.get("student_answer") != student_answer:
                    raise HTTPException(422, "提交标识已用于另一道题或不同作答，请使用新的提交标识")
                return {**existing, "duplicate": True}
        now = datetime.now()
        rec = {
            "student_id": student_id,
            "question_id": question_id,
            "kp_ids": kp_ids,
            "correct": int(bool(correct)),
            "duration_sec": round(float(duration_sec), 1),
            "timestamp": now.isoformat(timespec="seconds"),
            "student_answer": student_answer,
        }
        if submission_id is not None:
            rec["submission_id"] = submission_id
        self.data["records"].append(rec)

        day = now.strftime("%Y-%m-%d")
        per_student = self.data["study_time"].setdefault(str(student_id), {})
        per_student[day] = round(per_student.get(day, 0) + max(0, float(duration_sec)), 1)

        self._save()
        return {**rec, "duplicate": False} if submission_id is not None else rec

    def add_snapshot(self, student_id: int, mastery_map: Dict[int, float]):
        """留档一次诊断快照（进步曲线的掌握度数据源）"""
        if not mastery_map:
            return
        with self._lock:
            return self._add_snapshot_locked(student_id, mastery_map)

    def _add_snapshot_locked(self, student_id: int, mastery_map: Dict[int, float]):
        values = list(mastery_map.values())
        self.data["snapshots"].append({
            "student_id": student_id,
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "avg_mastery": round(sum(values) / len(values), 4),
            "per_kp": {str(k): round(float(v), 4) for k, v in mastery_map.items()},
        })
        self._save()

    # ---------- 查询 ----------

    def get_progress(self, student_id: int) -> Dict:
        """进步曲线数据：学习时长 / 正确率 / 掌握度三条趋势"""
        sid = str(student_id)

        # 1. 每日学习时长（分钟）
        daily_time = [
            {"date": day, "minutes": round(sec / 60, 1)}
            for day, sec in sorted(self.data["study_time"].get(sid, {}).items())
        ]

        # 2. 每日正确率
        by_day: Dict[str, List[int]] = {}
        for r in self.data["records"]:
            if r["student_id"] != student_id:
                continue
            day = r["timestamp"][:10]
            by_day.setdefault(day, []).append(r["correct"])
        accuracy_trend = [
            {"date": day, "accuracy": round(sum(v) / len(v), 4), "count": len(v)}
            for day, v in sorted(by_day.items())
        ]

        # 3. 掌握度快照序列
        mastery_snapshots = [
            {"timestamp": s["timestamp"], "avg_mastery": s["avg_mastery"]}
            for s in self.data["snapshots"] if s["student_id"] == student_id
        ]

        return {
            "student_id": student_id,
            "daily_time": daily_time,
            "accuracy_trend": accuracy_trend,
            "mastery_snapshots": mastery_snapshots,
        }

    def get_wrongbook(self, student_id: int) -> Dict:
        """错题本：做过且错过的题，取最近一次状态，关联题库解析与错因"""
        from utils.question_bank import get_question_by_id

        # 每题只保留最近一次记录
        latest: Dict[str, Dict] = {}
        for r in self.data["records"]:
            if r["student_id"] == student_id:
                latest[r["question_id"]] = r

        items = []
        for qid, rec in latest.items():
            if rec["correct"] == 1:
                continue  # 最近一次已做对，不算当前错题
            q = get_question_by_id(qid)
            if q is None:
                continue
            items.append({
                "question_id": qid,
                "kp_ids": [q["kp_id"]],
                "difficulty": q["difficulty"],
                "stem": q["stem"],
                "options": q["options"],
                "error_pattern": q.get("error_pattern"),
                "last_wrong_at": rec["timestamp"],
                "student_answer": rec.get("student_answer"),
            })

        return {"student_id": student_id, "wrong_count": len(items), "items": items}


# 模块级单例：server 直接 from utils.progress_tracker import tracker
tracker = ProgressTracker(_DATA_DIR)


if __name__ == "__main__":
    # 自检：写入→查询→清理（使用临时学生ID 999999，不污染真实数据）
    SID = 999999
    tracker.add_practice(SID, "Q027", [45], False, 65)
    tracker.add_practice(SID, "Q039", [52], True, 30)
    tracker.add_snapshot(SID, {45: 0.32, 52: 0.55})

    p = tracker.get_progress(SID)
    print(f"[自检] 每日时长: {p['daily_time']}")
    print(f"[自检] 正确率趋势: {p['accuracy_trend']}")
    print(f"[自检] 掌握度快照: {p['mastery_snapshots']}")

    wb = tracker.get_wrongbook(SID)
    print(f"[自检] 错题本: {wb['wrong_count']} 题，第一题错因 = "
          f"{wb['items'][0]['error_pattern'] if wb['items'] else '无'}")

    # 清理自检数据
    tracker.data["records"] = [r for r in tracker.data["records"] if r["student_id"] != SID]
    tracker.data["snapshots"] = [s for s in tracker.data["snapshots"] if s["student_id"] != SID]
    tracker.data["study_time"].pop(str(SID), None)
    tracker._save()
    print("[自检] 已清理测试数据，progress_data.json 恢复干净")
