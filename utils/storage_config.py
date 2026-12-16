"""运行时存储配置。

本系统以单机 JSON 仓储为唯一存储实现：所有业务数据保存在 ``data/`` 下的 JSON
文件里，不依赖外部数据库，便于独立部署与离线演示。
"""
from __future__ import annotations

from typing import Dict


def storage_status(environ=None) -> Dict:
    return {"mode": "json", "ready": True,
            "message": "单机 JSON 存储（数据保存在 data/ 目录）"}
