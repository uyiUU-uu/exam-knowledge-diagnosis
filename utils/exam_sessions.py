"""考试会话存储：让批改、诊断与学习记录拥有同一个业务主键。"""
import json
import os
import threading
import uuid
from datetime import datetime
from enum import Enum
from typing import Dict, List, Optional


class ExamSessionStatus(str, Enum):
    """考试会话状态机"""
    GRADING = "grading"           # 批改中
    REVIEW_PENDING = "review_pending"  # 待复核
    DIAGNOSED = "diagnosed"       # 诊断完成
    RECHECKED = "rechecked"       # 复核完成（含练习回写后的再诊断）


class ExamSessionStore:
    def __init__(self, data_dir: str):
        self.path = os.path.join(data_dir, "exam_sessions.json")
        self.lock = threading.RLock()
        self.data = self._load()

    def _load(self) -> Dict:
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, json.JSONDecodeError):
            return {"sessions": {}}

    def _save(self) -> None:
        # 调用者已持有锁；临时文件 + 替换保证进程中断时旧文件仍可读。
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    def create(self, name: str, source: str = "answer_sheet", owner_id: Optional[str] = None) -> Dict:
        with self.lock:
            sid = "exam_" + uuid.uuid4().hex[:12]
            item = {"id": sid, "name": (name or "未命名考试").strip()[:80],
                    "source": source, "created_at": datetime.now().isoformat(timespec="seconds"),
                    "status": ExamSessionStatus.GRADING.value}
            if owner_id is not None:
                item["owner_id"] = str(owner_id)
            self.data.setdefault("sessions", {})[sid] = item
            self._save()
            return dict(item)

    def get(self, session_id: str) -> Optional[Dict]:
        item = self.data.get("sessions", {}).get(session_id)
        return dict(item) if item else None

    def list(self, limit: int = 20) -> List[Dict]:
        items = list(self.data.get("sessions", {}).values())
        items.sort(key=lambda x: x.get("updated_at") or x.get("created_at") or "", reverse=True)
        return [dict(item) for item in items[:max(1, min(int(limit or 20), 100))]]

    def set_status(self, session_id: str, status: str) -> None:
        # 验证状态合法性
        try:
            ExamSessionStatus(status)
        except ValueError:
            raise ValueError(f"无效的会话状态: {status}，合法值: {[s.value for s in ExamSessionStatus]}")
        with self.lock:
            item = self.data.get("sessions", {}).get(session_id)
            if item:
                item["status"] = status
                item["updated_at"] = datetime.now().isoformat(timespec="seconds")
                self._save()


_DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
exam_sessions = ExamSessionStore(_DATA_DIR)
