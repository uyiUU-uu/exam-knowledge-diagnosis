"""Private, restart-safe scan drafts for the single-process deployment."""
import copy
import json
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ScanStore:
    def __init__(self, directory):
        self.root = Path(directory)
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        # A killed worker cannot still be processing a persisted draft.
        for path in self.root.glob("job_*.json"):
            with self.lock:
                item = self.get(path.stem)
                if item and item.get("status") in {"queued", "recognizing", "grading"}:
                    item.update(status="failed", error="服务重启中断了任务。已保存原图；请重新提交识别，或查看已保存的考试结果。")
                    self.save(item)

    def path(self, item_id):
        if not re.fullmatch(r"(?:exam|job)_[a-f0-9]{24}", item_id):
            raise ValueError("无效的扫描记录编号")
        return self.root / (item_id + ".json")

    def get(self, item_id):
        path = self.path(item_id)
        with self.lock:
            if not path.exists():
                return None
            with path.open(encoding="utf-8") as stream:
                return json.load(stream)

    def save(self, item):
        with self.lock:
            data = copy.deepcopy(item)
            data["updated_at"] = now()
            path = self.path(data["id"])
            temporary = path.with_suffix(".tmp")
            with temporary.open("w", encoding="utf-8") as stream:
                json.dump(data, stream, ensure_ascii=False, allow_nan=False)
            os.replace(temporary, path)
            return data

    def update(self, item_id, **changes):
        with self.lock:
            item = self.get(item_id)
            item.update(changes)
            return self.save(item)

    def list(self, kind, owner, admin=False, limit=50):
        with self.lock:
            items = [self.get(path.stem) for path in self.root.glob(kind + "_*.json")]
        items = [x for x in items if x and (admin or x.get("owner") == owner)]
        return sorted(items, key=lambda x: x.get("updated_at", ""), reverse=True)[:limit]

    def page_path(self, job_id, page_id):
        self.path(job_id)
        if not re.fullmatch(r"p[0-9]{3}", page_id):
            raise ValueError("无效的扫描页编号")
        return self.root / job_id / (page_id + ".png")
