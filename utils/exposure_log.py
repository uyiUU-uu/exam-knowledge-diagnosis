"""
曝光日志（JSONL 追加写）
==========================
记录「一次推荐展示了哪些题」—— 推荐系统的负样本来源与效果度量的地基。
没有曝光日志，任何排序模型都学不了（只有"答过的题"有标签，未曝光样本缺失
= 严重选择偏差）。

**为什么不用 progress_tracker**：它是整文件 JSON 覆盖写、无并发控制
（utils/progress_tracker.py:52-54）。曝光写入频率远高于答题
（一次处方推 10 道 = 10 条曝光 vs 1 条作答），沿用覆盖写会造成
IO 放大 + 并发丢写。故曝光日志独立为 JSONL 追加写。

单行 schema：
    {
      "ts":     "2026-09-18T10:05:58",     # 秒级时间戳
      "sid":    "1",                        # 学生编号（字符串，最小化标识）
      "scene":  "prescription",             # 场景：prescription / practice / homework
      "policy": "weighted_v1",              # 生效的排序策略版本
      "items":  ["practice:Q027", ...],     # 统一键列表（禁止裸 id）
      "rank":   [1, 2, 3],                  # 若为空表示 item 顺序即展位序
      "batch":  "b7f3c1a2"                  # 同一次推荐共享，便于按次聚合
    }

对外接口：
- log_exposure(student_id, scene, policy, items, rank=None) -> dict
- log_answers(...)                     复用同一文件记录"作答暴露"（可选）
- tail(limit)                          读最近 N 行
- query(student_id, scene, policy, limit)
- stats()                              行数 / 大小 / 场景分布
- rotate_if_needed()                   超过阈值自动切分
"""

import json
import os
import sys
import threading
import uuid
from collections import Counter
from datetime import datetime
from typing import Dict, Iterable, List, Optional

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils.item_master import make_key, split_key, BareIdError    # noqa: E402

_DATA_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
LOG_PATH = os.path.join(_DATA_DIR, "exposure_log.jsonl")
ROTATE_BYTES = 8 * 1024 * 1024      # 8 MB 切分，避免单文件无限增长

_LOCK = threading.Lock()


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _normalize_items(items: Iterable) -> List[str]:
    """统一键校验：裸 id 直接抛错，绝不静默收录。"""
    out: List[str] = []
    for it in items:
        if isinstance(it, dict):
            key = it.get("key") or it.get("item_key")
            if not key:
                # 允许 {"source","raw_id"} 形式，但仍显式声明来源
                if it.get("source") and it.get("raw_id") is not None:
                    key = make_key(it["source"], it["raw_id"])
                else:
                    raise BareIdError(
                        f"曝光条目缺少统一键：{it!r}；"
                        f"请用 {{'key': 'practice:Q027'}} 或显式 source+raw_id")
        else:
            key = it
        split_key(str(key))     # 校验，裸 id 在此抛出
        out.append(str(key))
    return out


def rotate_if_needed() -> Optional[str]:
    """日志超过阈值时切分为 .1/.2/…，返回新路径（未切分返回 None）。"""
    if not os.path.exists(LOG_PATH):
        return None
    if os.path.getsize(LOG_PATH) < ROTATE_BYTES:
        return None
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    rotated = f"{LOG_PATH}.{stamp}"
    os.replace(LOG_PATH, rotated)
    return rotated


def log_exposure(student_id, scene: str, policy: str,
                 items: Iterable, rank: Optional[List[int]] = None,
                 batch: Optional[str] = None, **extra) -> Dict:
    """追加一次曝光记录（一次推荐 = 一行）。返回写入的记录。"""
    keys = _normalize_items(items)
    if not keys:
        return {"written": 0, "reason": "empty_items"}

    rec = {
        "ts": _now(),
        "sid": str(student_id),
        "scene": str(scene),
        "policy": str(policy),
        "items": keys,
        "rank": list(rank) if rank else list(range(1, len(keys) + 1)),
        "batch": batch or uuid.uuid4().hex[:8],
    }
    if extra:
        rec.update(extra)

    line = json.dumps(rec, ensure_ascii=False) + "\n"
    with _LOCK:
        rotate_if_needed()
        os.makedirs(_DATA_DIR, exist_ok=True)
        # O_APPEND：多线程/多进程下单行写入原子，避免覆盖写丢数据
        fd = os.open(LOG_PATH, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        try:
            os.write(fd, line.encode("utf-8"))
        finally:
            os.close(fd)
    return {"written": len(keys), "batch": rec["batch"], "ts": rec["ts"]}


def _iter_lines():
    if not os.path.exists(LOG_PATH):
        return
    with open(LOG_PATH, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


def tail(limit: int = 50) -> List[Dict]:
    """读最近 limit 行（内存友好：只留环形缓冲）。"""
    buf: List[Dict] = []
    for rec in _iter_lines():
        buf.append(rec)
        if len(buf) > limit:
            buf.pop(0)
    return buf


def query(student_id=None, scene: Optional[str] = None,
          policy: Optional[str] = None, limit: int = 200) -> List[Dict]:
    """按 学生 / 场景 / 策略 过滤（新→旧）。"""
    sid = str(student_id) if student_id is not None else None
    out: List[Dict] = []
    for rec in _iter_lines():
        if sid is not None and rec.get("sid") != sid:
            continue
        if scene is not None and rec.get("scene") != scene:
            continue
        if policy is not None and rec.get("policy") != policy:
            continue
        out.append(rec)
    return out[-limit:][::-1]


def exposure_counts(student_id=None) -> Counter:
    """每个统一键被曝光过多少次（做"新颖性"特征用）。"""
    sid = str(student_id) if student_id is not None else None
    c: Counter = Counter()
    for rec in _iter_lines():
        if sid is not None and rec.get("sid") != sid:
            continue
        c.update(rec.get("items", []))
    return c


def answered_keys(student_id=None) -> set:
    """已被该生作答过的题（练习记录 + 作业提交），与曝光区分开。"""
    keys = set()
    path = os.path.join(_DATA_DIR, "progress_data.json")
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                for r in json.load(f).get("records", []):
                    if sid_filter(r.get("student_id"), student_id):
                        keys.add(make_key("practice", r.get("question_id")))
        except (json.JSONDecodeError, OSError):
            pass
    path = os.path.join(_DATA_DIR, "homework.json")
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                for hw in json.load(f).get("homeworks", []):
                    for sid, sub in (hw.get("submissions") or {}).items():
                        if not sid_filter(sid, student_id):
                            continue
                        for qid in (sub.get("answers") or {}):
                            keys.add(make_key("practice", qid))
        except (json.JSONDecodeError, OSError):
            pass
    return keys


def sid_filter(rec_sid, want) -> bool:
    if want is None:
        return True
    return str(rec_sid) == str(want)


def stats() -> Dict:
    n = 0
    scenes: Counter = Counter()
    policies: Counter = Counter()
    students = set()
    for rec in _iter_lines():
        n += 1
        scenes[rec.get("scene")] += 1
        policies[rec.get("policy")] += 1
        students.add(rec.get("sid"))
    size = os.path.getsize(LOG_PATH) if os.path.exists(LOG_PATH) else 0
    return {
        "path": LOG_PATH,
        "exists": os.path.exists(LOG_PATH),
        "lines": n,
        "size_bytes": size,
        "students": len(students),
        "scenes": dict(scenes),
        "policies": dict(policies),
    }


if __name__ == "__main__":
    SID = "999999"      # 自检学生号，跑完清理
    before = stats()["lines"]

    r1 = log_exposure(SID, "prescription", "weighted_v1",
                      ["practice:Q027", "practice:Q021", "examset:351"])
    print(f"[自检] 写入 3 条曝光 -> {r1}")

    r2 = log_exposure(SID, "prescription", "weighted_v1",
                      [{"source": "practice", "raw_id": "Q045"}],
                      rank=[1], note="dict 形式条目")
    print(f"[自检] 写入 dict 形式条目 -> {r2}")

    # 裸 id 必须被拦住（这是"禁止裸 id 跨模块传递"的落地检查）
    try:
        log_exposure(SID, "prescription", "weighted_v1", ["Q027"])
        raise SystemExit("[自检失败] 裸 id 未被拦截！")
    except BareIdError:
        print("[自检] 裸 id 拦截正常（log_exposure(['Q027']) -> BareIdError）")

    print(f"[自检] tail(3) = {json.dumps(tail(3), ensure_ascii=False)}")
    print(f"[自检] exposure_counts('{SID}') = "
          f"{dict(exposure_counts(SID))}")
    after = stats()
    print(f"[自检] 行数 {before} -> {after['lines']}，场景分布 {after['scenes']}")

    # 清理自检写入（保留其他真实数据）：重写文件，剔掉 SID 的行
    if os.path.exists(LOG_PATH):
        keep = [json.dumps(r, ensure_ascii=False)
                for r in _iter_lines() if r.get("sid") != SID]
        with open(LOG_PATH, "w", encoding="utf-8") as f:
            for line in keep:
                f.write(line + "\n")
        print(f"[自检] 已清理自检行，剩余 {len(keep)} 行")
