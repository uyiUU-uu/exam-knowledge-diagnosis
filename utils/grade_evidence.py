"""Collect persisted, judged exam evidence into an isolated training processor.

The caller owns the processor copy and the training/version lock. This module
does not write the grade store, load a question bank, or update the live model.
Only the latest submission for a student/session survives. A later pending
submission also supersedes that session's previously imported formal evidence.
"""
from collections import Counter
from contextlib import nullcontext
import copy
from datetime import datetime, timezone
import hashlib
import json
import math
from numbers import Real
from types import SimpleNamespace

from grading.code_analyzer import DimensionScore
from grading.dimension_mapper import (
    DEFAULT_PASS_THRESHOLD, collect_question_kps, dims_to_kp_mastery, valid_score,
)
from grading.rubric import get_dimension
from utils.student_id import resolve_raw_student_id


def _identifier(value):
    return "" if value is None else str(value).strip()


def _binary(value):
    return valid_score(value) and value in (0, 1)


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _items(value):
    return value if isinstance(value, (list, tuple)) else []


def _well_formed_entry(entry):
    for field in ("answer_records", "programming", "short_answer", "needs_review"):
        if entry.get(field) is not None and not isinstance(entry[field], (list, tuple)):
            return False
    for field in ("objective", "question_snapshots", "mastery_by_question"):
        if entry.get(field) is not None and not isinstance(entry[field], dict):
            return False
    objective = _mapping(entry.get("objective"))
    return objective.get("results") is None or isinstance(objective["results"], (list, tuple))


def _time_order(value):
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return stamp.timestamp()
    except (TypeError, ValueError, OverflowError):
        return float("-inf")


def _legacy_fingerprint(entry):
    """Ignore mutable scores/review fields so a review keeps its event identity.

    Historical rows have no durable session UUID. Immutable submitted answers
    distinguish simultaneous exams; an occurrence suffix distinguishes even
    identical submissions retained in the same historical store snapshot.
    """
    identity = {
        "questions": entry.get("question_snapshots") or {},
        "answers": entry.get("submitted_answers") or {},
        "objective": [(item.get("question_id"), item.get("given"))
                      for item in _items(_mapping(entry.get("objective")).get("results"))
                      if isinstance(item, dict)],
        "question_ids": sorted({_identifier(item.get("question_raw_id") or item.get("question_id"))
                                for group in (entry.get("answer_records"), entry.get("programming"),
                                              entry.get("short_answer"),
                                              _mapping(entry.get("objective")).get("results"))
                                for item in _items(group) if isinstance(item, dict)}),
    }
    payload = json.dumps(identity, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:20]


def _selected_exams(history, proc, stats):
    # Use the same alias resolution as the live merge, without registering a
    # student merely because they have a pending answer in the grade store.
    aliases = SimpleNamespace(student_map=dict(proc.student_map))
    latest, legacy, occurrences = {}, [], Counter()
    order = 0
    for owner, entries in history.items():
        owner = _identifier(owner)
        if not owner or not isinstance(entries, list):
            stats["skipped_invalid"] += 1
            continue
        raw_sid = resolve_raw_student_id(owner, aliases) or owner
        aliases.student_map.setdefault(raw_sid, -1)
        for entry in entries:
            stats["entries_examined"] += 1
            order += 1
            if not isinstance(entry, dict):
                stats["skipped_invalid"] += 1
                continue
            session = _identifier(entry.get("session_id"))
            if session:
                key = raw_sid, session
                rank = _time_order(entry.get("timestamp")), order
                if key not in latest or rank > latest[key][0]:
                    latest[key] = rank, entry
            else:
                timestamp = _identifier(entry.get("timestamp")) or "missing"
                fingerprint = _legacy_fingerprint(entry)
                key = raw_sid, timestamp, fingerprint
                occurrences[key] += 1
                token = f"legacy:{timestamp}:{fingerprint}:{occurrences[key]}"
                legacy.append((raw_sid, token, entry))
    selected = [(sid, session, pair[1]) for (sid, session), pair in latest.items()] + legacy
    stats["selected_exams"] = len(selected)
    return selected


def _scores(mapping, allowed, slots=False):
    """Validate the declared KP evidence; unrelated KP values cannot expand it."""
    if mapping is None:
        return {}, True
    if not isinstance(mapping, dict):
        return {}, False
    scores = {}
    for key, item in mapping.items():
        declared = collect_question_kps({"kp_id": key})
        if not declared or declared[0] not in allowed:
            continue
        if slots:
            value = item.get("score") if isinstance(item, dict) else getattr(item, "score", None)
        else:
            value = item
        if not valid_score(value):
            return {}, False
        scores[declared[0]] = float(value)
    return scores, True


def _was_reviewed(result, evidence):
    if _identifier(result.get("note")).startswith("人工裁决"):
        return True
    for item in evidence.values() if isinstance(evidence, dict) else []:
        dims = item.get("source_dims", []) if isinstance(item, dict) else getattr(item, "source_dims", [])
        if isinstance(dims, (list, tuple)) and any(str(dim).startswith("REVIEW:") for dim in dims):
            return True
    return False


def _dimension_scores(result, allowed):
    scores = {}
    dimensions = result.get("dimensions") or {}
    if not isinstance(dimensions, dict):
        return {}, False
    for dim_id, item in dimensions.items():
        if not isinstance(item, dict):
            return {}, False
        if item.get("score") is None:
            continue  # Missing evidence stays missing, rather than becoming zero.
        weight = item.get("weight", 1.0)
        if not valid_score(item.get("score")) or isinstance(weight, bool):
            return {}, False
        try:
            weight = float(weight)
        except (TypeError, ValueError, OverflowError):
            return {}, False
        if not (0 < weight < float("inf")):
            return {}, False
        rubric = get_dimension(str(dim_id))
        kps = item.get("kp_ids", rubric.kp_ids if rubric else [])
        if not isinstance(kps, (list, tuple, set)):
            return {}, False
        kps = collect_question_kps({"kp_ids": kps})
        scores[str(dim_id)] = DimensionScore(
            str(dim_id), str(item.get("name", "")), kps,
            float(item["score"]), 1.0, str(item.get("method", "")), weight,
            bool(item.get("approximated", False)),
        )
    return {kp: item.score for kp, item in dims_to_kp_mastery(scores, allowed_kp_ids=allowed).items()}, True


def _record_for_question(entry, qid, raw, result, kind, available_kps, stats):
    evidence = _mapping(entry.get("mastery_by_question")).get(qid, {})
    reviewed = _was_reviewed(result or {}, evidence)
    pending = {
        _identifier(item.get("question_id")) if isinstance(item, dict) else _identifier(item)
        for item in _items(entry.get("needs_review"))
    }
    if qid in pending or (result and (result.get("pending") or result.get("needs_review"))):
        stats["skipped_pending"] += 1
        return None
    if result and not reviewed:
        status = result.get("scoring_status") or {}
        if not isinstance(status, dict):
            stats["skipped_invalid"] += 1
            return None
        logic = _mapping(result.get("dimensions")).get("D003", {})
        if (isinstance(status, dict) and status.get("complete") is False or
                isinstance(logic, dict) and logic and
                (logic.get("approximated") or logic.get("method") not in ("sandbox", "llm", "manual"))):
            stats["skipped_pending"] += 1
            return None

    snapshots = _mapping(entry.get("question_snapshots"))
    # An existing immutable snapshot is authoritative even when it declares no
    # KP. We never substitute the live question bank or generic scored dimensions.
    question = snapshots.get(qid) if qid in snapshots else (result or raw or {})
    if not isinstance(question, dict):
        stats["skipped_invalid"] += 1
        return None
    allowed = [kp for kp in collect_question_kps(question) if kp in available_kps]
    if not allowed and qid not in snapshots and raw:
        allowed = [kp for kp in collect_question_kps(raw) if kp in available_kps]
    if not allowed:
        stats["skipped_unmapped_kp"] += 1
        return None

    if result:
        if kind == "objective":
            if not _binary(result.get("correct")):
                stats["skipped_pending"] += 1
                return None
            correct = int(result["correct"])
            ratio = float(correct)
            score, maximum = result.get("score"), result.get("max_score")
            if score is not None:
                try:
                    ratio = score / maximum
                except (TypeError, ZeroDivisionError):
                    stats["skipped_invalid"] += 1
                    return None
                if (isinstance(score, bool) or not isinstance(maximum, Real) or
                        isinstance(maximum, bool) or not math.isfinite(maximum) or
                        maximum <= 0 or not valid_score(ratio)):
                    stats["skipped_invalid"] += 1
                    return None
        else:
            ratio = result.get("overall")
            if not valid_score(ratio):
                stats["skipped_pending"] += 1
                return None
            correct = int(ratio >= DEFAULT_PASS_THRESHOLD)
    elif raw and _binary(raw.get("correct")):
        correct, ratio = int(raw["correct"]), float(raw["correct"])
    else:
        stats["skipped_invalid"] += 1
        return None

    if reviewed:
        # Review is the newest judgment. Old dimensions and raw threshold labels
        # cannot override a teacher's continuous replacement score.
        kp_scores = {kp: float(ratio) for kp in allowed}
    else:
        kp_scores, valid = _scores((raw or {}).get("kp_scores"), allowed)
        if not valid:
            stats["skipped_invalid"] += 1
            return None
        if not kp_scores:
            kp_scores, valid = _scores(evidence, allowed, slots=True)
            if not valid:
                stats["skipped_invalid"] += 1
                return None
        if not kp_scores and result and kind != "objective":
            kp_scores, valid = _dimension_scores(result, allowed)
            if not valid:
                stats["skipped_invalid"] += 1
                return None
        if not kp_scores and (kind == "objective" or
                              result and not result.get("dimensions")):
            kp_scores = {kp: float(ratio) for kp in allowed}
    return allowed, correct, kp_scores


def collect_grade_evidence(proc, store, kg):
    """Upsert formal exam records in ``proc``; return aggregate counts only.

    New student/question mappings are allowed here because the caller will train
    a new model version. Existing live-merge events share exactly the identity
    ``exam:{session}:{canonical_student_raw_id}:{question_id}``. Legacy events
    use their timestamp, immutable-content fingerprint and occurrence number.
    The store snapshot is read under its own lock when available. The caller
    must supply an isolated processor; this function intentionally mutates it.
    """
    stats = {name: 0 for name in (
        "entries_examined", "selected_exams", "added_records", "updated_records",
        "unchanged_records", "removed_records", "skipped_pending", "skipped_invalid",
        "skipped_unmapped_kp",
    )}
    stats.update(records_before=len(proc.records), records_after=len(proc.records), changed=False)
    # Graph edits may have filtered records before this collector is called.
    proc._events = {record.event_id for record in proc.records if record.event_id}
    if store is None:
        return stats
    with getattr(store, "_lock", None) or nullcontext():
        history = copy.deepcopy(store.list_all())
    if not isinstance(history, dict):
        stats["skipped_invalid"] += 1
        return stats
    available_kps = {kp for kp in kg.nodes if 1 <= kp <= proc.num_kp}
    for raw_sid, session, entry in _selected_exams(history, proc, stats):
        if not _well_formed_entry(entry):
            stats["skipped_invalid"] += 1
            # A malformed replacement cannot leave an older exam eligible.
            entry = {}
        raw_records, results = {}, {}
        for item in _items(entry.get("answer_records")):
            if isinstance(item, dict):
                qid = _identifier(item.get("question_raw_id"))
                if qid:
                    raw_records[qid] = item
        objective = _mapping(entry.get("objective"))
        for kind, group in (("objective", objective.get("results")),
                            ("programming", entry.get("programming")),
                            ("short_answer", entry.get("short_answer"))):
            for item in _items(group):
                if isinstance(item, dict) and _identifier(item.get("question_id")):
                    results[_identifier(item["question_id"])] = kind, item
        prefix = f"exam:{session}:{raw_sid}:"
        desired = {}
        for qid in sorted(raw_records.keys() | results.keys()):
            kind, result = results.get(qid, (None, None))
            record = _record_for_question(entry, qid, raw_records.get(qid), result,
                                          kind, available_kps, stats)
            if record is not None:
                desired[prefix + qid] = qid, record

        # Latest session evidence is a replacement, including a later incomplete
        # regrade. Base CSV/practice records and other exams are unaffected.
        removed = {record.event_id for record in proc.records
                   if record.event_id and record.event_id.startswith(prefix)
                   and record.event_id not in desired}
        if removed:
            proc.records = [record for record in proc.records if record.event_id not in removed]
            proc._events.difference_update(removed)
            stats["removed_records"] += len(removed)
        for event, (qid, (kps, correct, kp_scores)) in desired.items():
            existed = event in proc._events
            try:
                changed = proc.add_record(raw_sid, qid, kps, correct,
                                          kp_scores=kp_scores, event_id=event)
            except (ValueError, TypeError):
                stats["skipped_invalid"] += 1
                continue
            stats[("updated_records" if existed else "added_records") if changed else "unchanged_records"] += 1
    observed = stats["added_records"] + stats["updated_records"] + stats["unchanged_records"]
    source_changed = False
    if observed and "synthetic" in getattr(proc, "source_type", "") and proc.source_type != "synthetic_and_observed":
        proc.source_type = "synthetic_and_observed"
        source_changed = True
    stats["records_after"] = len(proc.records)
    stats["changed"] = bool(stats["added_records"] or stats["updated_records"] or stats["removed_records"] or source_changed)
    return stats
