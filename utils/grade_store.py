"""
批改结果落库（闭环关键一环）
================================
把 /api/grade/exam 的自动批改结果持久化到 data/grade_records.json，
实现「接收答卷 → 自动批改 → 批改后自动生成报告」的端到端闭环：

- grade_exam 批改成功后 save_exam 落库（逐题明细 + 维度 + 卷面体检 + 安全扫描）
- /api/grade/report/{sid} 基于落库记录生成个人批改报告
- get_class_report 融合 class_wrong_detail 的共性错题，使班级报告反映真实批改

单机演示：整文件读写，不做并发控制。
"""

import copy
import json
import os
import sys
import threading
from datetime import datetime
from typing import Dict, List, Any, Optional

# 与 server.py / progress_tracker.py 保持一致：把项目根目录加入 sys.path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_DATA_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")


class GradeStore:
    """批改记录存储（按 student_id 存历史，取最新一份用于报告）"""

    def __init__(self, data_dir: str):
        os.makedirs(data_dir, exist_ok=True)
        self.filepath = os.path.join(data_dir, "grade_records.json")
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
        return {"exams": {}}

    def _save(self):
        """原子替换，避免服务中断或并发写入留下半截 JSON 文件。"""
        with self._lock:
            tmp = self.filepath + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.filepath)

    # ---------- 写入 ----------

    def save_exam(self, student_id: str, raw: Dict, session_id: Optional[str] = None) -> Dict:
        """落库一次完整批改（精简存储，保留报告与聚合所需字段）"""
        with self._lock:
            return self._save_exam_locked(student_id, raw, session_id)

    def _save_exam_locked(self, student_id: str, raw: Dict, session_id: Optional[str] = None) -> Dict:
        obj = raw.get("objective", {})
        entry = {
            "student_id": str(student_id),
            "session_id": session_id,
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "llm_available": raw.get("llm_available", False),
            "summary": raw.get("summary", {}),
            "objective": {
                "summary": obj.get("summary", {}),
                "results": [{
                    "question_id": r.get("question_id"),
                    "qtype": r.get("qtype"),
                    "correct": r.get("correct"),
                    "score": r.get("score"),
                    "max_score": r.get("max_score"),
                    "given": r.get("given"),
                    "expected": r.get("expected"),
                    "needs_review": r.get("needs_review"),
                    "confidence": r.get("confidence"),
                    "detail": r.get("detail"),
                } for r in obj.get("results", [])],
            },
            "programming": [{
                "question_id": p.get("question_id"),
                "type": p.get("type"),
                "kp_id": p.get("kp_id"),
                "overall": p.get("overall"),
                "provisional_overall": p.get("provisional_overall"),
                "scoring_status": copy.deepcopy(p.get("scoring_status", {})),
                "max_score": p.get("max_score", 1.0),
                "pending": p.get("pending", False),
                "dimensions": copy.deepcopy(p.get("dimensions", {})),
                "note": p.get("note"),
                "summary": p.get("summary", {}),
                "sandbox": copy.deepcopy(p.get("sandbox", {})),
            } for p in raw.get("programming", [])],
            "short_answer": [{
                "question_id": x.get("question_id"),
                "type": x.get("type"),
                "kp_id": x.get("kp_id"),
                "overall": x.get("overall"),
                "provisional_overall": x.get("provisional_overall"),
                "scoring_status": copy.deepcopy(x.get("scoring_status", {})),
                "max_score": x.get("max_score", 1.0),
                "dimensions": copy.deepcopy(x.get("dimensions", {})),
                "pending": x.get("pending"),
                "note": x.get("note"),
            } for x in raw.get("short_answer", [])],
            "kp_mastery": copy.deepcopy(raw.get("kp_mastery", {})),
            "mastery_by_question": copy.deepcopy(raw.get("mastery_by_question", {})),
            "question_snapshots": copy.deepcopy(raw.get("question_snapshots", {})),
            "scan_source": copy.deepcopy(raw.get("scan_source", {})),
            "submitted_answers": copy.deepcopy(raw.get("submitted_answers", {})),
            "answer_records": copy.deepcopy(raw.get("answer_records", [])),
            "needs_review": raw.get("needs_review", []),
            "enqueued_reviews": raw.get("enqueued_reviews", 0),
            "security": {
                "risk_level": (raw.get("security") or {}).get("risk_level"),
                "flagged_count": len((raw.get("security") or {}).get("flagged") or []),
                "flagged": (raw.get("security") or {}).get("flagged", []) or [],
            },
            "screening": raw.get("screening", {}),
            "merged_to_diagnosis": raw.get("merged_to_diagnosis", 0),
        }
        # 自动建立/更新学生档案（新导入学生不能被跳过）
        registry = (student_store if os.path.abspath(os.path.dirname(self.filepath)) == os.path.abspath(_DATA_DIR)
                    else StudentStore(os.path.dirname(self.filepath)))
        registry.upsert(student_id)
        self.data.setdefault("exams", {})
        lst = self.data["exams"].setdefault(str(student_id), [])
        lst.append(entry)
        if len(lst) > 20:
            self.data["exams"][str(student_id)] = lst[-20:]
        self._save()
        return entry

    # ---------- 查询 ----------

    def get_exam(self, student_id: str, session_id: Optional[str] = None) -> Optional[Dict]:
        """取该学生最新一份批改记录"""
        lst = self.data.get("exams", {}).get(str(student_id), [])
        if not lst:
            return None
        if session_id is None:
            return lst[-1]
        for item in reversed(lst):
            if item.get("session_id") == session_id:
                return item
        return None

    def get_exam_exact(self, student_id: str, session_id: Optional[str]) -> Optional[Dict]:
        """取指定会话的最新记录；None 只匹配旧的无会话报告。"""
        with self._lock:
            entries = self.data.get("exams", {}).get(str(student_id), [])
            return next((item for item in reversed(entries)
                         if item.get("session_id") == session_id), None)

    def get_session_exams(self, session_id: str) -> Dict[str, Dict]:
        """返回某次考试每名学生的最新批改记录，绝不混入其他考试。"""
        result = {}
        for student_id, items in self.data.get("exams", {}).items():
            for item in reversed(items):
                if item.get("session_id") == session_id:
                    result[student_id] = item
                    break
        return result

    def apply_practice_result(self, session_id: str, student_id: str, kp_id: int,
                              correct: bool, question_id: Optional[str] = None,
                              submission_id: Optional[str] = None) -> Optional[Dict]:
        """把处方练习结果回写到该考试会话的知识点掌握度。

        自动批改给出的 kp_mastery 是本次考试后的诊断起点；练习结果作为新证据，
        用温和的平滑更新，避免一道题把掌握度拉满或打穿。
        """
        with self._lock:
            return self._apply_practice_result_locked(session_id, student_id, kp_id, correct, question_id, submission_id)

    def _apply_practice_result_locked(self, session_id, student_id, kp_id, correct, question_id=None, submission_id=None):
        e = self.get_exam(student_id, session_id)
        if not e:
            return None
        if submission_id and submission_id in e.setdefault('practice_submission_ids', []):
            return {'duplicate': True, 'kp_id': int(kp_id)}
        key = str(kp_id)
        kp_mastery = e.setdefault("kp_mastery", {})
        slot = kp_mastery.setdefault(key, {"score": 0.0})
        old_score = float(slot.get("score", 0.0) or 0.0)
        if "baseline_score" not in slot:
            slot["baseline_score"] = round(old_score, 4)

        count = int(slot.get("practice_count", 0) or 0)
        correct_count = int(slot.get("practice_correct", 0) or 0) + (1 if correct else 0)
        evidence = 1.0 if correct else 0.0
        alpha = max(0.18, 0.35 / (count + 1))
        new_score = old_score * (1.0 - alpha) + evidence * alpha
        new_score = max(0.0, min(1.0, new_score))

        slot["score"] = round(new_score, 4)
        slot["practice_count"] = count + 1
        slot["practice_correct"] = correct_count
        slot["last_practice"] = {
            "question_id": question_id,
            "correct": bool(correct),
            "timestamp": datetime.now().isoformat(timespec="seconds"),
        }
        e["practice_updated_at"] = slot["last_practice"]["timestamp"]
        if submission_id:
            e['practice_submission_ids'].append(submission_id)
        self._save()
        return {
            "kp_id": int(kp_id),
            "old_score": round(old_score, 4),
            "new_score": round(new_score, 4),
            "delta": round(new_score - old_score, 4),
            "baseline_score": round(float(slot.get("baseline_score", old_score)), 4),
            "practice_count": slot["practice_count"],
            "practice_correct": slot["practice_correct"],
        }

    def record_reassessment(self, student_id, session_id, snapshot):
        with self._lock:
            entry = self.get_exam(student_id, session_id)
            if entry is None:
                return False
            entry.setdefault('reassessments', []).append(copy.deepcopy(snapshot))
            entry['reassessed_at'] = snapshot['created_at']
            self._save()
            return True

    def list_student_sessions(self, student_id):
        from utils.student_id import parse_student_id
        result = {}
        for sid, entries in self.data.get('exams', {}).items():
            try:
                same = parse_student_id(sid) == parse_student_id(student_id)
            except Exception:
                same = str(sid) == str(student_id)
            if same:
                for entry in reversed(entries):
                    if entry.get('session_id'):
                        result.setdefault(entry['session_id'], entry)
        return list(result.values())

    def apply_review_decision(self, student_id: str, question_id: str,
                              verdict: str, score: Optional[float] = None,
                              session_id: Optional[str] = None) -> bool:
        """把人工裁决结果回写进最新一份批改记录，返回是否命中。

        历史缺陷：/api/review/decide 只更新复核队列（并可回流诊断），却不改落库的成绩单，
        于是个人报告里的 needs_review 永远不减少、总分永远是「暂定」，
        人工复核在成绩侧等于白做（闭环断在最后一步）。
        这里把裁决落到该题的实际得分上，并把它从待复核清单里摘掉。
        """
        with self._lock:
            return self._apply_review_decision_locked(student_id, question_id, verdict, score, session_id)

    def _apply_review_decision_locked(self, student_id: str, question_id: str,
                                      verdict: str, score: Optional[float] = None,
                                      session_id: Optional[str] = None) -> bool:
        e = self.get_exam_exact(student_id, session_id)
        if not e:
            return False
        s = 1.0 if verdict == "correct" else (0.0 if verdict == "wrong" else float(score or 0.0))
        s = max(0.0, min(1.0, s))
        hit = False

        for r in e.get("objective", {}).get("results", []):
            if r.get("question_id") != question_id:
                continue
            mx = r.get("max_score") or 1.0
            r["score"] = round(mx * s, 4)
            r["correct"] = 1 if s >= 0.6 else 0
            r["needs_review"] = False
            hit = True
        for p in e.get("programming", []):
            if p.get("question_id") == question_id:
                p["overall"] = round(s, 4)
                p["pending"] = False
                p["note"] = f"人工裁决：{verdict}"
                hit = True
        for x in e.get("short_answer", []):
            if x.get("question_id") == question_id:
                x["overall"] = round(s, 4)
                x["pending"] = False
                x["note"] = f"人工裁决：{verdict}"
                hit = True

        # 从待复核清单移除（同一题可能有多条，一并清掉）
        before = len(e.get("needs_review", []))
        e["needs_review"] = [n for n in e.get("needs_review", [])
                             if n.get("question_id") != question_id]
        if len(e["needs_review"]) != before:
            hit = True

        if hit:
            self._refresh_review_mastery(e, question_id, s)
            self._save()
        return hit

    @staticmethod
    def _refresh_review_mastery(entry: Dict, question_id: str, score: float) -> None:
        """Replace this question's provisional evidence; never append it twice."""
        from grading.grader import default_lookup
        from grading.dimension_mapper import collect_question_kps

        snapshots = entry.get("question_snapshots") or {}
        evidence = entry.setdefault("mastery_by_question", {})
        pending = {x.get("question_id") for x in entry.get("needs_review", [])}
        # Older records did not retain question-level evidence. Reconstruct only
        # judged questions rather than retaining an aggregate we cannot correct.
        for group in (entry.get("objective", {}).get("results", []),
                      entry.get("programming", []), entry.get("short_answer", [])):
            for result in group:
                qid = result.get("question_id")
                if qid in evidence or qid in pending or qid == question_id:
                    continue
                value = result.get("overall")
                if "correct" in result:
                    value = (float(result.get("score") or 0) / float(result.get("max_score") or 1)
                             if result.get("correct") is not None else None)
                if value is None:
                    continue
                q = snapshots.get(qid) or default_lookup(qid) or result
                evidence[qid] = {str(kp): {"kp_id": kp, "score": float(value), "weight": 1,
                                            "source_dims": [f"GRADE:{qid}"]}
                                 for kp in collect_question_kps(q)}
        question = snapshots.get(question_id) or default_lookup(question_id) or {}
        evidence[question_id] = {str(kp): {"kp_id": kp, "score": score, "weight": 1,
                                          "source_dims": [f"REVIEW:{question_id}"]}
                                 for kp in collect_question_kps(question)}
        merged = {}
        for qid, items in evidence.items():
            if qid in pending:
                continue
            for kp, item in items.items():
                slot = merged.setdefault(str(kp), {"kp_id": int(kp), "score": 0.0, "weight": 0.0, "source_dims": []})
                weight = float(item.get("weight") or 1)
                slot["score"] += float(item.get("score") or 0) * weight
                slot["weight"] += weight
                slot["source_dims"].extend(item.get("source_dims") or [])
        for item in merged.values():
            item["score"] = round(item["score"] / item["weight"], 4)
        entry["kp_mastery"] = merged
        record = {"student_raw_id": entry["student_id"], "question_raw_id": question_id,
                  "kp_ids": collect_question_kps(question), "correct": int(score >= .6)}
        entry["answer_records"] = [x for x in entry.get("answer_records", []) if x.get("question_raw_id") != question_id]
        if record["kp_ids"]:
            entry["answer_records"].append(record)

    def list_all(self) -> Dict:
        """所有学生批改记录 {sid: [entry, ...]}"""
        return self.data.get("exams", {})

    def class_wrong_detail(self, top: int = 5) -> List[Dict]:
        """聚合共性错题（来自批改流水线的错误作答），返回计数 + kp_id 兜底"""
        counter: Dict[str, int] = {}
        kp_by_q: Dict[str, Any] = {}
        for sid, lst in self.data.get("exams", {}).items():
            for e in lst:
                for r in e.get("objective", {}).get("results", []):
                    if r.get("correct") == 0:
                        counter[r["question_id"]] = counter.get(r["question_id"], 0) + 1
                for p in e.get("programming", []):
                    if p.get("overall") is not None and p["overall"] < 0.6:
                        counter[p["question_id"]] = counter.get(p["question_id"], 0) + 1
                        kp_by_q[p["question_id"]] = p.get("kp_id")
                for x in e.get("short_answer", []):
                    if x.get("pending"):
                        counter[x["question_id"]] = counter.get(x["question_id"], 0) + 1
                        kp_by_q[x["question_id"]] = x.get("kp_id")
        return [{"question_id": qid, "wrong_count": cnt, "kp_id": kp_by_q.get(qid)}
                for qid, cnt in sorted(counter.items(), key=lambda kv: kv[1], reverse=True)[:top]]

    def class_code_failure_stats(self, student_ids=None, session_id=None) -> Dict:
        """聚合编程题沙箱失败类型；只保留教学统计，不含隐藏用例内容。"""
        counts: Dict[str, int] = {}
        total = 0
        for sid, entries in self.data.get("exams", {}).items():
            if student_ids is not None and sid not in student_ids:
                continue
            for entry in entries:
                if session_id is not None and entry.get('session_id') != session_id:
                    continue
                for item in entry.get("programming", []):
                    sandbox = item.get("sandbox") or {}
                    if not sandbox.get("enabled"):
                        continue
                    total += 1
                    for kind in sandbox.get("failure_types") or []:
                        counts[kind] = counts.get(kind, 0) + 1
        return {"evaluated_programs": total, "failure_types": counts}


# 模块级单例：server 直接 from utils.grade_store import grade_store
grade_store = GradeStore(_DATA_DIR)


class StudentStore:
    """学生档案存储：学号、姓名、班级、分组等基础信息"""
    def __init__(self, data_dir: str):
        self.path = os.path.join(data_dir, "students.json")
        self._lock = threading.RLock()
        self.data = self._load()

    def _load(self) -> Dict:
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, json.JSONDecodeError):
            return {"students": {}}

    def _save(self) -> None:
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    def upsert(self, student_id: str, name: str = "", class_name: str = "", group: str = "") -> Dict:
        """创建或更新学生档案。批改时自动调用，确保新导入学生不被跳过。"""
        with self._lock:
            return self._upsert_locked(student_id, name, class_name, group)

    def _upsert_locked(self, student_id: str, name: str = "", class_name: str = "", group: str = "") -> Dict:
        sid = str(student_id)
        now = datetime.now().isoformat(timespec="seconds")
        existing = self.data.setdefault("students", {}).get(sid, {})
        self.data["students"][sid] = {
            "student_id": sid,
            "name": name or existing.get("name", ""),
            "class_name": class_name or existing.get("class_name", ""),
            "group": group or existing.get("group", ""),
            "created_at": existing.get("created_at", now),
            "updated_at": now,
        }
        self._save()
        return self.data["students"][sid]

    def get(self, student_id: str) -> Optional[Dict]:
        return self.data.get("students", {}).get(str(student_id))

    def list_all(self) -> List[Dict]:
        return list(self.data.get("students", {}).values())


student_store = StudentStore(_DATA_DIR)


if __name__ == "__main__":
    # 自检：确认落库文件与统计口径
    print("[自检] 批改记录文件:", grade_store.filepath)
    print("[自检] 当前记录学生数:", len(grade_store.list_all()))
