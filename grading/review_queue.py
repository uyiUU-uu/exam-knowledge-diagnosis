"""
人工复核队列（方案「人机协同复核」在现有技术栈下的最小闭环）
================================
把判分过程中「无法确定 / 高风险 / 规则无法判定」的题项沉淀为复核队列，供教师逐题裁决，
裁决结果可一键回流进认知诊断数据流——机器分被人工纠正后能真正影响后续分析。

持久化：data/review_queue.json（与项目现有 JSON 持久化一致，无数据库依赖）。
并发：模块内加锁，适配单进程多线程 FastAPI。

对外接口：
- enqueue(student_id, students_items) -> int        批量入队（自动去重，返回新增条数）
- list_items(status=None, student_id=None) -> List  查询（默认按创建时间倒序）
- decide(item_id, verdict, score, reviewer, comment) -> Optional[Dict]  裁决
- stats() -> Dict                                   队列统计
- clear(status=None) -> int                         清理（测试/维护用）
"""

from typing import List, Dict, Optional, Any
from datetime import datetime
import json
import os
import threading
import uuid

_QUEUE_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "review_queue.json")

_LOCK = threading.RLock()

# 裁决选项
VERDICT_CORRECT = "correct"     # 判对
VERDICT_WRONG = "wrong"         # 判错
VERDICT_PARTIAL = "partial"     # 部分正确（附 score）

STATUS_PENDING = "pending"
STATUS_RESOLVED = "resolved"

_MAX_ANSWER_STORE = 2000        # 队列内保存的作答上限（字符），避免文件膨胀


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _load() -> Dict:
    if not os.path.exists(_QUEUE_PATH):
        return {"version": "1.0", "items": []}
    try:
        with open(_QUEUE_PATH, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or "items" not in data:
            return {"version": "1.0", "items": []}
        return data
    except (OSError, json.JSONDecodeError):
        return {"version": "1.0", "items": []}


def _save(data: Dict) -> None:
    os.makedirs(os.path.dirname(_QUEUE_PATH), exist_ok=True)
    tmp = _QUEUE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, _QUEUE_PATH)          # 原子替换，避免写坏文件


def _new_id() -> str:
    return "RV" + uuid.uuid4().hex[:10]


def enqueue(student_id: str, items: List[Dict], session_id: Optional[str] = None) -> int:
    """
    批量入队。items 元素：{question_id, qtype?, reason?, answer?, auto_score?}
    同一 (student_id, question_id) 已有 pending 记录时跳过（去重）。返回新增条数。
    """
    if not items:
        return 0
    with _LOCK:
        data = _load()
        existing = {(it.get("student_id"), it.get("question_id"), it.get("session_id"))
                    for it in data["items"] if it.get("status") == STATUS_PENDING}
        added = 0
        for it in items:
            qid = str(it.get("question_id", ""))
            key = (str(student_id), qid, session_id)
            if not qid or key in existing:
                continue
            ans = it.get("answer")
            if ans is not None and not isinstance(ans, str):
                ans = str(ans)
            data["items"].append({
                "id": _new_id(),
                "created_at": _now(),
                "student_id": str(student_id),
                "session_id": session_id,
                "question_id": qid,
                "qtype": it.get("qtype", ""),
                "reason": it.get("reason", ""),
                "answer": (ans or "")[:_MAX_ANSWER_STORE],
                "auto_score": it.get("auto_score"),
                "status": STATUS_PENDING,
                "verdict": None,
                "score": None,
                "reviewer": None,
                "comment": "",
                "decided_at": None,
            })
            existing.add(key)
            added += 1
        if added:
            _save(data)
        return added


def list_items(status: Optional[str] = None,
               student_id: Optional[str] = None,
               session_id: Optional[str] = None) -> List[Dict]:
    """查询队列（按创建时间倒序）。status/student_id/session_id 可选过滤。"""
    with _LOCK:
        items = _load()["items"]
    if status:
        items = [it for it in items if it.get("status") == status]
    if student_id:
        items = [it for it in items if str(it.get("student_id")) == str(student_id)]
    if session_id:
        items = [it for it in items if it.get("session_id") == session_id]
    # 稳定排序：pending 在前，再按创建时间倒序
    items = sorted(items,
                   key=lambda x: (x.get("status") != STATUS_PENDING, x.get("created_at", "")),
                   reverse=False)
    return list(reversed(items))


def get_item(item_id: str) -> Optional[Dict]:
    with _LOCK:
        for it in _load()["items"]:
            if it.get("id") == item_id:
                return dict(it)
    return None


def decide(item_id: str, verdict: str,
           score: Optional[float] = None,
           reviewer: str = "teacher",
           comment: str = "") -> Optional[Dict]:
    """
    裁决一条待复核项。verdict ∈ {correct, wrong, partial}。
    返回裁决后的记录；未找到返回 None。
    """
    if verdict not in (VERDICT_CORRECT, VERDICT_WRONG, VERDICT_PARTIAL):
        raise ValueError(f"非法裁决: {verdict}")
    with _LOCK:
        data = _load()
        for it in data["items"]:
            if it.get("id") != item_id:
                continue
            if it.get("status") != STATUS_PENDING:
                raise ValueError("该题已完成复核，请刷新结果")
            it["status"] = STATUS_RESOLVED
            it["verdict"] = verdict
            it["score"] = (None if verdict == VERDICT_CORRECT else
                           (0.0 if verdict == VERDICT_WRONG else score))
            if verdict == VERDICT_CORRECT:
                it["score"] = 1.0
            it["reviewer"] = reviewer
            it["comment"] = comment
            it["decided_at"] = _now()
            _save(data)
            return dict(it)
    return None


def stats() -> Dict:
    """队列统计：待复核 / 已裁决 / 各裁决分布。"""
    with _LOCK:
        items = _load()["items"]
    pending = [it for it in items if it.get("status") == STATUS_PENDING]
    resolved = [it for it in items if it.get("status") == STATUS_RESOLVED]
    by_verdict: Dict[str, int] = {}
    for it in resolved:
        v = it.get("verdict") or "unknown"
        by_verdict[v] = by_verdict.get(v, 0) + 1
    return {
        "total": len(items),
        "pending": len(pending),
        "resolved": len(resolved),
        "by_verdict": by_verdict,
        "queue_path": _QUEUE_PATH,
    }


def clear(status: Optional[str] = None) -> int:
    """清理队列（status=None 全清）。返回删除条数。维护/测试用。"""
    with _LOCK:
        data = _load()
        before = len(data["items"])
        if status:
            data["items"] = [it for it in data["items"] if it.get("status") != status]
        else:
            data["items"] = []
        _save(data)
        return before - len(data["items"])
