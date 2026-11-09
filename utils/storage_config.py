"""运行时存储配置与 PostgreSQL 就绪检查。

当前业务仓储仍以 JSON 为默认实现。选择 postgres 模式时，本模块在启动前验证
连接与迁移表，防止把“已配置 DATABASE_URL”误当成“应用已安全切库”。
"""
from __future__ import annotations

import os
from typing import Dict

REQUIRED_TABLES = {"students", "exam_sessions", "grade_reports", "practice_records", "mastery_snapshots", "homeworks", "review_items"}


def storage_settings(environ=None) -> Dict[str, str]:
    env = environ if environ is not None else os.environ
    mode = env.get("DATA_BACKEND", "json").strip().lower()
    if mode not in {"json", "postgres"}:
        raise ValueError("DATA_BACKEND 只能是 json 或 postgres")
    return {"mode": mode, "database_url": env.get("DATABASE_URL", "").strip()}


def storage_status(environ=None) -> Dict:
    settings = storage_settings(environ)
    if settings["mode"] == "json":
        return {"mode": "json", "ready": True,
                "message": "单机 JSON 存储（仅适合单进程试点；生产请迁移 PostgreSQL）"}
    url = settings["database_url"]
    if not url.startswith("postgres"):
        return {"mode": "postgres", "ready": False, "message": "DATABASE_URL 未配置为 PostgreSQL URL"}
    try:
        import psycopg
        with psycopg.connect(url, connect_timeout=5) as conn, conn.cursor() as cur:
            cur.execute("SELECT tablename FROM pg_tables WHERE schemaname='public'")
            existing = {row[0] for row in cur.fetchall()}
    except ImportError:
        return {"mode": "postgres", "ready": False, "message": "未安装 psycopg；请安装 requirements-postgres.txt"}
    except Exception as exc:
        return {"mode": "postgres", "ready": False, "message": f"PostgreSQL 连接失败：{type(exc).__name__}"}
    missing = sorted(REQUIRED_TABLES - existing)
    if missing:
        return {"mode": "postgres", "ready": False, "message": "数据库未完成迁移", "missing_tables": missing}
    return {"mode": "postgres", "ready": True, "message": "PostgreSQL 已连接，迁移表完整"}
