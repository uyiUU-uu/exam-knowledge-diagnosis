"""
作业管理模块（D2 教师端作业布置）
================================
作业实体：标题、题目列表、截止时间、发布对象、提交记录（含得分）。
JSON 持久化于 data/homework.json。

对外接口（模块级单例 hw_manager）：
- create(title, question_ids, deadline, target)       创建作业
- list_all(total_students)                             教师视角：作业 + 完成情况统计
- get_detail(hw_id, hide_answer=True)                  作业详情（学生作答用，默认不含答案）
- get_pending(student_id)                              学生视角：待办 / 已完成
- submit(hw_id, student_id, answers, tracker, ...)     提交批改 + 逐题记入进度

说明：进程内锁保护作业写入；稳定练习事件标识支持失败重试。
作业与练习分别持久化，提交不构成跨仓储原子事务。
"""

import json
import copy
import os
import sys
import threading
from datetime import datetime
from typing import Dict, List, Optional
from utils.homework_submission import homework_submission_id

# 与 server.py 保持一致：项目根目录入 sys.path，保证 from utils.xxx import 可用
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_DATA_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")


def _target_students(target: str) -> List[str]:
    """将 ``students:1,2`` 转为学生集合；all 保持全体可见。"""
    if not isinstance(target, str) or not target.startswith("students:"):
        return []
    return [sid.strip() for sid in target.removeprefix("students:").split(",") if sid.strip()]


class HomeworkManager:
    """作业管理：创建 / 统计 / 待办 / 提交批改"""

    def __init__(self, data_dir: str):
        os.makedirs(data_dir, exist_ok=True)
        self.filepath = os.path.join(data_dir, "homework.json")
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
        return {"homeworks": [], "counter": 0}

    def _save(self):
        tmp = self.filepath + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.filepath)

    def _find(self, hw_id: str) -> Optional[Dict]:
        for hw in self.data["homeworks"]:
            if hw["id"] == hw_id:
                return hw
        return None

    # ---------- 创建 ----------

    def create(self, title: str, question_ids: List[str],
               deadline: str = "", target: str = "all", owner_id: Optional[str] = None) -> Dict:
        with self._lock:
            return self._create_locked(title, question_ids, deadline, target, owner_id)

    def _create_locked(self, title: str, question_ids: List[str], deadline: str, target: str, owner_id: Optional[str] = None) -> Dict:
        self.data["counter"] += 1
        hw = {
            "id": f"HW{self.data['counter']:03d}",
            "title": title,
            "question_ids": question_ids,
            "deadline": deadline,
            "target": target,
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "submissions": {},
        }
        if owner_id is not None:
            hw["owner_id"] = str(owner_id)
        self.data["homeworks"].append(hw)
        self._save()
        return hw

    # ---------- 教师视角 ----------

    def list_all(self, total_students: int) -> List[Dict]:
        out = []
        for hw in self.data["homeworks"]:
            subs = hw["submissions"]
            scores = [s["score"] for s in subs.values()]
            targets = _target_students(hw.get("target", "all"))
            out.append({
                "id": hw["id"], "title": hw["title"],
                "question_count": len(hw["question_ids"]),
                "deadline": hw["deadline"], "created_at": hw["created_at"],
                "submitted": len(subs), "total_students": len(targets) if targets else total_students,
                "avg_score": round(sum(scores) / len(scores), 1) if scores else None,
                "owner_id": hw.get("owner_id"), "target": hw.get("target", "all"),
            })
        out.sort(key=lambda x: x["created_at"], reverse=True)
        return out

    # ---------- 学生视角 ----------

    def get_detail(self, hw_id: str, hide_answer: bool = True, student_id: Optional[int] = None) -> Optional[Dict]:
        from utils.question_bank import get_question_by_id
        hw = self._find(hw_id)
        if not hw:
            return None
        targets = _target_students(hw.get("target", "all"))
        from api.security import same_student_id
        if student_id is not None and targets and not any(same_student_id(student_id, target) for target in targets):
            return None
        questions = []
        for qid in hw["question_ids"]:
            q = get_question_by_id(qid)
            if q:
                item = dict(q)
                if hide_answer:
                    for key in ("answer", "analysis", "correct_answer", "reference_code", "solution"):
                        item.pop(key, None)
                questions.append(item)
        result = {**hw, "questions": questions}
        if student_id is not None:
            result["submissions"] = {sid: dict(submission) for sid, submission in hw.get("submissions", {}).items()
                                     if same_student_id(sid, student_id)}
            result.pop("target", None)
            result.pop("owner_id", None)
        return result

    def get_pending(self, student_id: int) -> Dict:
        from api.security import same_student_id
        sid = str(student_id)
        pending, done = [], []
        for hw in self.data["homeworks"]:
            targets = _target_students(hw.get("target", "all"))
            if targets and not any(same_student_id(sid, target) for target in targets):
                continue
            info = {"id": hw["id"], "title": hw["title"],
                    "question_count": len(hw["question_ids"]),
                    "deadline": hw["deadline"]}
            sub = next((value for student, value in hw["submissions"].items() if same_student_id(student, sid)), None)
            if sub:
                done.append({**info, "score": sub["score"], "total": sub["total"],
                             "submitted_at": sub["submitted_at"]})
            else:
                pending.append(info)
        return {"pending": pending, "done": done}

    # ---------- 提交 ----------

    def submit(self, hw_id: str, student_id: int, answers: Dict[str, str],
               tracker, duration_sec: float = 0) -> Optional[Dict]:
        """提交作业：逐题批改计分，每题记入进度（错题自动进错题本）"""
        with self._lock:
            return self._submit_locked(hw_id, student_id, answers, tracker, duration_sec)

    def _submit_locked(self, hw_id: str, student_id: int, answers: Dict[str, str], tracker, duration_sec: float = 0) -> Optional[Dict]:
        from utils.question_bank import get_question_by_id
        hw = self._find(hw_id)
        if not hw:
            return None
        targets = _target_students(hw.get("target", "all"))
        from api.security import same_student_id
        if targets and not any(same_student_id(student_id, target) for target in targets):
            return None
        total_q = len(hw["question_ids"])
        per_q_time = round(duration_sec / total_q, 1) if total_q else 0

        sid = str(student_id)
        results, score = [], 0
        for qid in hw["question_ids"]:
            q = get_question_by_id(qid)
            if not q:
                continue
            given = answers.get(qid, "")
            correct = given.strip().upper() == q["answer"].strip().upper()
            if correct:
                score += 1
            tracker.add_practice(student_id, qid, [q["kp_id"]], correct, per_q_time, student_answer=given,
                                 submission_id=homework_submission_id(hw_id, student_id, qid, answers))
            results.append({
                "question_id": qid, "correct": correct,
                "correct_answer": q["answer"], "analysis": q["analysis"],
                "error_pattern": q.get("error_pattern"),
            })

        previous_submissions = copy.deepcopy(hw["submissions"])
        hw["submissions"][sid] = {
            "submitted_at": datetime.now().isoformat(timespec="seconds"),
            "answers": copy.deepcopy(answers), "score": score, "total": total_q,
        }
        try:
            self._save()
        except Exception:
            # Practice already written remains available for an idempotent retry,
            # while the failed homework must still appear as pending in memory.
            hw["submissions"] = previous_submissions
            raise
        return {"score": score, "total": total_q, "results": results}


# 模块级单例
hw_manager = HomeworkManager(_DATA_DIR)


if __name__ == "__main__":
    from utils.progress_tracker import tracker
    SID = 999999

    hw = hw_manager.create("自检作业", ["Q021", "Q027"], "2026-09-14")
    print(f"[自检] 创建作业 {hw['id']}：{hw['title']}（{len(hw['question_ids'])} 题）")

    d = hw_manager.get_detail(hw["id"])
    assert "answer" not in d["questions"][0], "学生端详情不应含答案"
    print("[自检] 学生端详情不含答案 ✓")

    r = hw_manager.submit(hw["id"], SID, {"Q021": "B", "Q027": "A"}, tracker, 120)
    print(f"[自检] 提交得分 {r['score']}/{r['total']}（Q021 对 / Q027 错）")
    assert r["score"] == 1

    p = hw_manager.get_pending(SID)
    print(f"[自检] 学生视角：待办 {len(p['pending'])}，已完成 {len(p['done'])}")
    assert len(p["done"]) == 1

    lst = hw_manager.list_all(total_students=252)
    print(f"[自检] 教师视角：{lst[0]['title']} 已交 {lst[0]['submitted']} 人")

    # 清理自检数据
    hw_manager.data["homeworks"] = [h for h in hw_manager.data["homeworks"] if h["id"] != hw["id"]]
    hw_manager.data["counter"] -= 1
    hw_manager._save()
    tracker.data["records"] = [x for x in tracker.data["records"] if x["student_id"] != SID]
    tracker.data["study_time"].pop(str(SID), None)
    tracker._save()
    print("[自检] 已清理测试数据")
