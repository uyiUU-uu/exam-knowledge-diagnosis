"""
统一题目主键注册表（item_master）
==================================
解决本项目里三套**互不相交**的题号体系造成的"串号"风险：

    source      命名空间     id 形态              内容  行为
    ---------   ----------   ------------------   ----  ----------------
    practice    Q001–Q107    单选自测题           有    极少（练习记录）
    exambank    J/F/P/S00x   判断/填空/编程/简答   有    有（批改落库后）
    examset     "1"–"800"    考试原始题号          无    有（75,600 条）

实测三者两两交集为 0（见 cross_namespace_report）。若不统一主键而把裸 id
跨模块传递，会出现"推荐了练习库的 Q027，批改却按考试集第 27 题查"这类串号。

统一键格式：`<source>:<raw_id>`，例如 `practice:Q027` / `examset:351`。
**禁止裸 id 跨模块传递**：resolve() 只接受统一键；需要按原始 id 查时走
lookup(source, raw_id)。误传裸 id 会抛 BareIdError，而不是静默查不到。

对外接口：
- build_registry(write=True)          重建注册表（写 data/item_master.json）
- load_registry(rebuild_if_missing)   读取（缺文件 / 源数据指纹变化时自动重建）
- registry_status()                   注册表与源数据是否同步（过期体检）
- resolve(item_key)                   统一键 -> 条目（裸 id 抛 BareIdError）
- lookup(source, raw_id)              源 + 原始 id -> 条目
- find_by_raw_id(raw_id)              跨源找出所有同名原始 id（串号体检）
- iter_items(**filters)               按 source / has_content / has_behavior / kp_id 过滤
- stats()                             统计
- cross_namespace_report()            三套体系的交集体检

落盘文件自带**源数据指纹**（source_fingerprint），读盘时比对，不一致即自动重建。
没有这层保护就会出现"题库补了 24 道挑战题、注册表还是旧的 83 题"——新题会被
推荐出去（推荐链路直接读 QUESTIONS）却答不了（作答链路查注册表 → 404），
闭环恰好断在最新补充的内容上，且从推荐侧完全看不出异常。
"""

import csv
import hashlib
import json
import os
import sys
from datetime import datetime
from typing import Dict, Iterator, List, Optional, Tuple

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_DATA_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
_REGISTRY_PATH = os.path.join(_DATA_DIR, "item_master.json")

SOURCE_PRACTICE = "practice"    # utils/question_bank.py  —— 练习自测题库
SOURCE_EXAM_BANK = "exambank"   # data/exam_bank.py       —— 批改子系统题库
SOURCE_EXAM_SET = "examset"     # data/c_exam_data.csv    —— 考试原始题号（无内容）

SOURCES: Tuple[str, ...] = (SOURCE_PRACTICE, SOURCE_EXAM_BANK, SOURCE_EXAM_SET)

# 统一键分隔符：源名里不含 ":"，raw_id 也不含，故 split(":", 1) 安全
_SEP = ":"


class ItemMasterError(Exception):
    """注册表相关错误基类"""


class BareIdError(ItemMasterError):
    """传入了裸 id 而不是统一键 —— 这正是要拦住的串号来源"""


class UnknownSourceError(ItemMasterError):
    """未知的命名空间"""


# ==================== 统一键 ====================

def make_key(source: str, raw_id) -> str:
    """构造统一键 `<source>:<raw_id>`。"""
    src = str(source).strip().lower()
    if src not in SOURCES:
        raise UnknownSourceError(
            f"未知题目来源 {source!r}，可选：{', '.join(SOURCES)}")
    rid = str(raw_id).strip()
    if not rid:
        raise ItemMasterError("raw_id 不能为空")
    if _SEP in rid:
        raise ItemMasterError(f"raw_id 不能包含 {_SEP!r}：{rid!r}")
    return f"{src}{_SEP}{rid}"


def split_key(key: str) -> Tuple[str, str]:
    """拆解统一键 -> (source, raw_id)。裸 id 抛 BareIdError。"""
    s = str(key)
    if _SEP not in s:
        raise BareIdError(
            f"需要统一键（形如 'practice:Q027'），收到裸 id {key!r}。"
            f"请用 make_key(source, raw_id) 显式声明来源。")
    src, rid = s.split(_SEP, 1)
    src = src.strip().lower()
    if src not in SOURCES:
        raise UnknownSourceError(f"未知题目来源 {src!r}，可选：{', '.join(SOURCES)}")
    return src, rid


# ==================== 各来源条目 ====================

def _practice_items() -> List[Dict]:
    from utils.question_bank import QUESTIONS
    return [{
        "source": SOURCE_PRACTICE,
        "raw_id": str(q["id"]),
        "kp_ids": [int(q["kp_id"])],
        "difficulty": q.get("difficulty"),
        "qtype": q.get("type"),
        "has_content": True,
    } for q in QUESTIONS]


def _exambank_items() -> List[Dict]:
    from data.exam_bank import EXAM_QUESTIONS
    return [{
        "source": SOURCE_EXAM_BANK,
        "raw_id": str(q["id"]),
        "kp_ids": [int(q["kp_id"])],
        "difficulty": q.get("difficulty"),
        "qtype": q.get("type"),
        "has_content": True,
    } for q in EXAM_QUESTIONS]


def _examset_items() -> List[Dict]:
    """考试集原始题号：有行为无内容（题干/答案不在数据里）。"""
    path = os.path.join(_DATA_DIR, "c_exam_data.csv")
    if not os.path.exists(path):
        return []
    seen: Dict[str, List[int]] = {}
    with open(path, encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            qid = str(row.get("question_id", "")).strip()
            if not qid or qid in seen:
                continue
            try:
                kps = json.loads(row.get("kp_ids") or "[]")
            except (json.JSONDecodeError, TypeError):
                kps = []
            seen[qid] = [int(k) for k in kps]
    return [{
        "source": SOURCE_EXAM_SET,
        "raw_id": qid,
        "kp_ids": kps,
        "difficulty": None,       # 数据里没有难度标注
        "qtype": None,
        "has_content": False,
    } for qid, kps in seen.items()]


# ==================== 行为计数 ====================

def _behavior_counts() -> Dict[str, Dict]:
    """聚合所有行为来源 -> {统一键: {"n", "correct"}}。

    行为来源：
    1. data/c_exam_data.csv        考试集答题记录（examset）
    2. data/progress_data.json     练习/作业做题记录（practice）
    3. data/homework.json          作业提交明细（practice）
    4. data/grade_records.json     批改落库明细（exambank）
    找不到的源静默跳过（这些文件是运行期产物，可能尚未生成）。
    """
    counts: Dict[str, Dict] = {}

    def bump(key: str, correct) -> None:
        rec = counts.setdefault(key, {"n": 0, "correct": 0})
        rec["n"] += 1
        rec["correct"] += 1 if correct else 0

    # 1) 考试集
    path = os.path.join(_DATA_DIR, "c_exam_data.csv")
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                qid = str(row.get("question_id", "")).strip()
                if not qid:
                    continue
                try:
                    ok = int(row.get("correct") or 0) == 1
                except (TypeError, ValueError):
                    ok = False
                bump(make_key(SOURCE_EXAM_SET, qid), ok)

    # 2) 练习记录
    path = os.path.join(_DATA_DIR, "progress_data.json")
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            for r in data.get("records", []):
                qid = str(r.get("question_id", "")).strip()
                if qid:
                    bump(make_key(SOURCE_PRACTICE, qid), r.get("correct"))
        except (json.JSONDecodeError, OSError):
            pass

    # 3) 作业提交（按标准答案判分，而不是"答了就默认对"）
    path = os.path.join(_DATA_DIR, "homework.json")
    if os.path.exists(path):
        try:
            from utils.question_bank import get_question_by_id
        except ImportError:
            get_question_by_id = lambda _qid: None      # noqa: E731
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            for hw in data.get("homeworks", []):
                for sub in (hw.get("submissions") or {}).values():
                    for qid, given in (sub.get("answers") or {}).items():
                        q = get_question_by_id(str(qid))
                        if q is None or given is None:
                            continue    # 判不了对错的就不计入，避免虚高
                        ok = (str(given).strip().upper()
                              == str(q.get("answer", "")).strip().upper())
                        bump(make_key(SOURCE_PRACTICE, qid), ok)
        except (json.JSONDecodeError, OSError):
            pass

    # 4) 批改落库
    path = os.path.join(_DATA_DIR, "grade_records.json")
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            for exam in (data.get("exams") or {}).values():
                if isinstance(exam, list):
                    exams = exam
                else:
                    exams = [exam]
                for e in exams:
                    for r in (e.get("objective") or {}).get("results", []):
                        qid = str(r.get("question_id", "")).strip()
                        if qid:
                            bump(make_key(SOURCE_EXAM_BANK, qid), r.get("correct"))
        except (json.JSONDecodeError, OSError):
            pass

    return counts


# ==================== 构建 / 读写 ====================

# ==================== 源数据指纹（防"注册表过期"） ====================
#
# 踩过的坑：往 question_bank 补了 24 道挑战题后，注册表里仍是旧的 83 题。
# 后果不是"少几道题"这么轻 —— 推荐链路直接读 QUESTIONS（所以新题会被推出去），
# 而作答口径走 require_practice_key → 注册表（所以新题一律 404）。
# 于是"推荐的题答不了"，闭环恰好断在新增内容上。
# 因此注册表必须自带源数据指纹，读盘时比对，不一致就自动重建。

_FINGERPRINT_KEY = "source_fingerprint"


def _file_sig(path: str) -> str:
    try:
        st = os.stat(path)
        return f"{int(st.st_mtime_ns)}:{st.st_size}"
    except OSError:
        return "-"


def source_fingerprint() -> str:
    """源数据指纹。**必须廉价**：内存读 + stat，不解析 7.5 万行 CSV。

    - practice / exambank：题量 + 排序 id 序列摘要（模块对象已在内存）
    - examset 与行为源：文件 mtime + size（避免每次加载都重解析大 CSV）
    """
    parts: List[str] = []
    try:
        from utils.question_bank import QUESTIONS
        ids = ",".join(sorted(str(q["id"]) for q in QUESTIONS))
        parts.append(f"practice:{len(QUESTIONS)}:"
                     f"{hashlib.sha1(ids.encode()).hexdigest()[:12]}")
    except Exception:                                   # noqa: BLE001
        parts.append("practice:?")
    try:
        from data.exam_bank import EXAM_QUESTIONS
        ids = ",".join(sorted(str(q["id"]) for q in EXAM_QUESTIONS))
        parts.append(f"exambank:{len(EXAM_QUESTIONS)}:"
                     f"{hashlib.sha1(ids.encode()).hexdigest()[:12]}")
    except Exception:                                   # noqa: BLE001
        parts.append("exambank:?")
    for name in ("c_exam_data.csv", "progress_data.json", "homework.json"):
        parts.append(f"{name}:{_file_sig(os.path.join(_DATA_DIR, name))}")
    return "|".join(parts)


def registry_status() -> Dict:
    """注册表与源数据是否同步（供自检/接口暴露，便于发现"过期注册表"）。"""
    current = source_fingerprint()
    stored = None
    if os.path.exists(_REGISTRY_PATH):
        try:
            with open(_REGISTRY_PATH, encoding="utf-8") as f:
                stored = json.load(f).get(_FINGERPRINT_KEY)
        except (json.JSONDecodeError, OSError):
            stored = None
    return {
        "path": _REGISTRY_PATH,
        "exists": os.path.exists(_REGISTRY_PATH),
        "generated_at": _reg().get("generated_at"),
        "stored_fingerprint": stored,
        "current_fingerprint": current,
        "stale": stored != current,
    }


def build_registry() -> Dict:
    """重建注册表（不落盘），返回 {"version", "generated_at", "counts", "items"}。"""
    items: Dict[str, Dict] = {}
    for entry in _practice_items() + _exambank_items() + _examset_items():
        key = make_key(entry["source"], entry["raw_id"])
        if key in items:
            raise ItemMasterError(f"注册表出现重复键：{key}")
        items[key] = entry

    counts = _behavior_counts()
    for key, rec in counts.items():
        if key in items:
            items[key]["has_behavior"] = True
            items[key]["behavior_n"] = rec["n"]
            items[key]["behavior_acc"] = round(rec["correct"] / rec["n"], 4) if rec["n"] else None

    for entry in items.values():
        entry.setdefault("has_behavior", False)
        entry.setdefault("behavior_n", 0)
        entry.setdefault("behavior_acc", None)

    per_source = {s: 0 for s in SOURCES}
    for entry in items.values():
        per_source[entry["source"]] += 1

    return {
        "version": 1,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "counts": per_source,
        _FINGERPRINT_KEY: source_fingerprint(),
        "items": items,
    }


def save_registry(registry: Optional[Dict] = None) -> str:
    """把注册表写入 data/item_master.json，返回路径。"""
    reg = registry or build_registry()
    os.makedirs(_DATA_DIR, exist_ok=True)
    tmp = _REGISTRY_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(reg, f, ensure_ascii=False, indent=1)
    os.replace(tmp, _REGISTRY_PATH)
    return _REGISTRY_PATH


def load_registry(rebuild_if_missing: bool = True, force: bool = False) -> Dict:
    """读取注册表；缺文件 / force=True / **源数据指纹变化**时重建并落盘。

    指纹比对是必需的：题库加题后若继续用旧注册表，新题会被推荐却答不了
    （require_practice_key 查不到 → 404），闭环断在最新补充的内容上。
    """
    if not force and os.path.exists(_REGISTRY_PATH):
        try:
            with open(_REGISTRY_PATH, encoding="utf-8") as f:
                reg = json.load(f)
            if reg.get("items") and reg.get("version") == 1:
                stored = reg.get(_FINGERPRINT_KEY)
                if stored and stored == source_fingerprint():
                    return reg
                # 指纹缺失或不一致 → 落到下面重建（不直接返回旧数据）
        except (json.JSONDecodeError, OSError):
            pass
    if not rebuild_if_missing:
        return {"version": 1, "generated_at": None, "counts": {}, "items": {}}
    reg = build_registry()
    try:
        save_registry(reg)
    except OSError:
        pass    # 只读环境下降级为内存注册表，不影响查询
    return reg


# ==================== 查询 ====================

_REG_CACHE: Optional[Dict] = None


def _reg() -> Dict:
    global _REG_CACHE
    if _REG_CACHE is None:
        _REG_CACHE = load_registry()
    return _REG_CACHE


def invalidate_cache() -> None:
    """题库/行为数据变更后调用，下次查询重新读盘。"""
    global _REG_CACHE
    _REG_CACHE = None


def resolve(item_key: str) -> Optional[Dict]:
    """统一键 -> 条目。传裸 id 抛 BareIdError（不静默返回 None）。"""
    split_key(item_key)             # 校验格式，裸 id 在此抛出
    return _reg()["items"].get(str(item_key))


def lookup(source: str, raw_id) -> Optional[Dict]:
    """按 源 + 原始 id 查询。"""
    return resolve(make_key(source, raw_id))


def resolve_lenient(raw: str) -> Tuple[Optional[str], Optional[Dict]]:
    """API 边界专用兼容入口：接受统一键或历史裸 id，返回 (统一键, 条目)。

    内部一律用统一键；这里只是为了不破坏既有前端/测试仍在传的 `Q027`。
    裸 id 会在 practice → exambank → examset 之间按注册表探测，
    命中多个源时按 practice 优先（内容题优先，保证可作答）。
    """
    s = str(raw or "").strip()
    if not s:
        return None, None
    if _SEP in s:
        return s, resolve(s)
    for src in (SOURCE_PRACTICE, SOURCE_EXAM_BANK, SOURCE_EXAM_SET):
        entry = _reg()["items"].get(make_key(src, s))
        if entry:
            return make_key(src, s), entry
    return None, None


def require_practice_key(raw: str) -> Tuple[str, Dict]:
    """要求必须是可作答的 practice 条目（内容题），否则抛错。

    用于 /api/practice/submit 这类"学生真的要做这道题"的入口 ——
    拦住"推荐的是练习库题、批改却按考试集查"的串号。
    """
    key, entry = resolve_lenient(raw)
    if entry is None:
        raise ItemMasterError(f"题目不存在于注册表：{raw!r}")
    if entry["source"] != SOURCE_PRACTICE:
        raise ItemMasterError(
            f"题目 {key} 属于 {entry['source']} 源，不可用于练习作答"
            f"（该源 has_content={entry.get('has_content')}）")
    if not entry.get("has_content"):
        raise ItemMasterError(f"题目 {key} 没有题干，无法作答")
    return key, entry


def find_by_raw_id(raw_id) -> List[Dict]:
    """跨源找出所有同名原始 id —— 用于串号体检。"""
    rid = str(raw_id).strip()
    out = []
    for src in SOURCES:
        entry = _reg()["items"].get(make_key(src, rid))
        if entry:
            out.append(entry)
    return out


def iter_items(source: Optional[str] = None,
               has_content: Optional[bool] = None,
               has_behavior: Optional[bool] = None,
               kp_id: Optional[int] = None) -> Iterator[Dict]:
    """按条件遍历条目。"""
    for entry in _reg()["items"].values():
        if source is not None and entry["source"] != source:
            continue
        if has_content is not None and bool(entry.get("has_content")) != has_content:
            continue
        if has_behavior is not None and bool(entry.get("has_behavior")) != has_behavior:
            continue
        if kp_id is not None and int(kp_id) not in entry.get("kp_ids", []):
            continue
        yield entry


def recommender_candidates() -> List[Dict]:
    """可进推荐池的条目 = 有内容（能作答）且未被用户排除。

    这是「内容侧 99 题 vs 行为侧 800 题」分居的落地口径：
    考试集的 800 题虽然行为数据充足，但没有题干，无法推荐给学生作答。
    """
    return list(iter_items(has_content=True))


# ==================== 统计与体检 ====================

def stats() -> Dict:
    """注册表统计。"""
    reg = _reg()
    items = reg["items"].values()
    by_source: Dict[str, Dict] = {}
    for entry in items:
        s = by_source.setdefault(entry["source"], {
            "total": 0, "with_content": 0, "with_behavior": 0, "behavior_rows": 0})
        s["total"] += 1
        s["with_content"] += 1 if entry.get("has_content") else 0
        s["with_behavior"] += 1 if entry.get("has_behavior") else 0
        s["behavior_rows"] += int(entry.get("behavior_n") or 0)
    return {
        "generated_at": reg.get("generated_at"),
        "total_items": len(reg["items"]),
        "by_source": by_source,
        "recommendable": len(recommender_candidates()),
    }


def cross_namespace_report() -> Dict:
    """三套题号体系的交集体检 —— 期望三者两两交集均为空。"""
    sets: Dict[str, set] = {}
    for src in SOURCES:
        sets[src] = {e["raw_id"] for e in iter_items(source=src)}
    pairs = {}
    for i, a in enumerate(SOURCES):
        for b in SOURCES[i + 1:]:
            inter = sorted(sets[a] & sets[b])
            pairs[f"{a}∩{b}"] = {"size": len(inter), "sample": inter[:5]}
    return {
        "sizes": {k: len(v) for k, v in sets.items()},
        "pairwise_overlap": pairs,
        "clean": all(v["size"] == 0 for v in pairs.values()),
    }


if __name__ == "__main__":
    reg = load_registry(force=True)
    print(f"[自检] 注册表已生成：{_REGISTRY_PATH}")
    s = stats()
    print(f"[自检] 条目总数 {s['total_items']}，可推荐（有内容）{s['recommendable']} 条")
    for src, d in s["by_source"].items():
        print(f"  - {src:9s} 共 {d['total']:4d} 条 | 有内容 {d['with_content']:4d} "
              f"| 有行为 {d['with_behavior']:4d} | 行为行数 {d['behavior_rows']}")

    rep = cross_namespace_report()
    print(f"[自检] 命名空间交集体检：clean={rep['clean']}  {rep['pairwise_overlap']}")

    # 裸 id 必须被拦住
    try:
        resolve("Q027")
        raise SystemExit("[自检失败] 裸 id 未被拦截！")
    except BareIdError:
        print("[自检] 裸 id 拦截正常（resolve('Q027') -> BareIdError）")

    e = resolve(make_key(SOURCE_PRACTICE, "Q027"))
    print(f"[自检] resolve('practice:Q027') -> kp_ids={e['kp_ids']} "
          f"difficulty={e['difficulty']} has_content={e['has_content']}")
    print(f"[自检] find_by_raw_id('351') -> "
          f"{[(x['source'], x['raw_id']) for x in find_by_raw_id('351')]}")
