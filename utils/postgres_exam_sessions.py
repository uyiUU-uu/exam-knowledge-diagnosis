"""PostgreSQL 考试会话仓储，兼容 ExamSessionStore 的公开接口。"""
from __future__ import annotations
import uuid
import threading
from datetime import datetime
from functools import wraps
from utils.exam_sessions import ExamSessionStatus


def _transaction(method):
    @wraps(method)
    def call(self, *args, **kwargs):
        with self._lock:
            try:
                result = method(self, *args, **kwargs)
                self._conn.commit()
                return result
            except Exception:
                self._conn.rollback()
                raise
    return call


class PostgresExamSessionStore:
    def __init__(self, database_url: str):
        import psycopg
        self._conn = psycopg.connect(database_url)
        self._lock = threading.RLock()
        # 兼容已部署的旧表：安全归属字段不可仅在新建库时存在。
        try:
            with self._conn.cursor() as cur:
                cur.execute("ALTER TABLE exam_sessions ADD COLUMN IF NOT EXISTS owner_id TEXT")
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            self._conn.close()
            raise

    @_transaction
    def create(self, name: str, source: str = "answer_sheet", owner_id=None):
        item = {"id": "exam_" + uuid.uuid4().hex[:12], "name": (name or "未命名考试").strip()[:80],
                "source": source, "created_at": datetime.now().isoformat(timespec="seconds"),
                "status": ExamSessionStatus.GRADING.value}
        if owner_id is not None:
            item["owner_id"] = str(owner_id)
        with self._conn.cursor() as cur:
            cur.execute("INSERT INTO exam_sessions(id,name,source,status,created_at,owner_id) VALUES (%s,%s,%s,%s,%s,%s)",
                        (item["id"], item["name"], item["source"], item["status"], item["created_at"], item.get("owner_id")))
        return item

    @_transaction
    def get(self, session_id: str):
        with self._conn.cursor() as cur:
            cur.execute("SELECT id,name,source,status,created_at,updated_at,owner_id FROM exam_sessions WHERE id=%s", (session_id,)); row = cur.fetchone()
        return self._row(row) if row else None

    @_transaction
    def list(self, limit: int = 20):
        with self._conn.cursor() as cur:
            cur.execute("SELECT id,name,source,status,created_at,updated_at,owner_id FROM exam_sessions ORDER BY COALESCE(updated_at,created_at) DESC LIMIT %s", (max(1, min(int(limit or 20), 100)),)); rows = cur.fetchall()
        return [self._row(row) for row in rows]

    @_transaction
    def set_status(self, session_id: str, status: str):
        try: ExamSessionStatus(status)
        except ValueError: raise ValueError("无效的会话状态: " + status)
        with self._conn.cursor() as cur:
            cur.execute("UPDATE exam_sessions SET status=%s,updated_at=now() WHERE id=%s", (status, session_id))

    @staticmethod
    def _row(row):
        keys = ("id", "name", "source", "status", "created_at", "updated_at", "owner_id")
        return {key: (value.isoformat(timespec="seconds") if hasattr(value, "isoformat") else value) for key, value in zip(keys, row) if value is not None}


def create_exam_session_store(database_url: str): return PostgresExamSessionStore(database_url)
