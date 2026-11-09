"""Rebuild-only persisted exam evidence: identity, provenance, and review safety."""
import copy
from types import SimpleNamespace

import pytest

from data.data_processor import DataProcessor
from utils.grade_evidence import collect_grade_evidence
from utils.grade_store import GradeStore


class ReadOnlyStore:
    """Return live data so an accidental collector mutation is observable."""

    def __init__(self, entries):
        self.entries = entries

    def list_all(self):
        return self.entries

    def _save(self):
        raise AssertionError("Evidence collection must not write the GradeStore")


@pytest.fixture
def graph():
    return SimpleNamespace(nodes={1: object(), 2: object(), 3: object()})


def exam(sid="new-student", session="session-1", qid="new-question", score=.75,
         *, kp_ids=(1,), timestamp="2026-10-09T12:00:00"):
    return {
        "student_id": sid,
        "session_id": session,
        "timestamp": timestamp,
        "question_snapshots": {qid: {"id": qid, "type": "short_answer", "kp_ids": list(kp_ids)}},
        "submitted_answers": {qid: "immutable submitted answer"},
        "short_answer": [{"question_id": qid, "overall": score, "pending": False,
                          "scoring_status": {"complete": True}, "dimensions": {}}],
        "answer_records": [{"student_raw_id": sid, "question_raw_id": qid,
                            "kp_ids": list(kp_ids), "correct": int(score >= .6),
                            "kp_scores": {str(kp): score for kp in kp_ids}}],
        "needs_review": [],
    }


def seeded_processor():
    proc = DataProcessor(num_kp=8)
    proc.add_record("1", "existing-question", [1], 0, kp_scores={1: .2})
    proc.source_type = "synthetic"
    return proc


def test_latest_session_registers_new_student_and_question_on_copy_only(graph):
    production = seeded_processor()
    before = copy.deepcopy(production.to_dict())
    proc = copy.deepcopy(production)
    old = exam(score=.2)
    latest = exam(score=.8, timestamp="2026-10-09T12:01:00")
    store = ReadOnlyStore({"new-student": [old, latest]})
    store_before = copy.deepcopy(store.entries)

    result = collect_grade_evidence(proc, store, graph)

    assert production.to_dict() == before
    assert store.entries == store_before
    assert proc.student_map["new-student"] == 2
    assert proc.question_map["new-question"] == 2
    assert len(proc.records) == 2
    assert proc.records[-1].kp_scores == {1: .8}
    assert proc.records[-1].event_id == "exam:session-1:new-student:new-question"
    assert proc.source_type == "synthetic_and_observed"
    assert result["changed"] is True
    assert result["added_records"] == 1
    assert result["records_before"] == 1 and result["records_after"] == 2


def test_existing_student_alias_uses_canonical_raw_id_and_root_event_format(graph):
    proc = seeded_processor()
    entry = exam(sid="S001", qid="alias-question")
    collect_grade_evidence(proc, ReadOnlyStore({"S001": [entry]}), graph)

    assert proc.student_map == {"1": 1}
    assert proc.records[-1].student_id == 1
    assert proc.records[-1].event_id == "exam:session-1:1:alias-question"


def test_distinct_sessions_keep_separate_exam_events(graph):
    proc = DataProcessor(8)
    entry1 = exam(session="first", score=.25)
    entry2 = exam(session="second", score=.85)
    collect_grade_evidence(proc, ReadOnlyStore({"new-student": [entry1, entry2]}), graph)

    assert len(proc.records) == 2
    assert {r.event_id for r in proc.records} == {
        "exam:first:new-student:new-question", "exam:second:new-student:new-question"}
    assert [r.kp_scores for r in proc.records] == [{1: .25}, {1: .85}]


def test_reviewed_same_exam_updates_instead_of_adding_a_second_record(graph):
    proc = DataProcessor(8)
    store = ReadOnlyStore({"new-student": [exam(score=.25)]})
    collect_grade_evidence(proc, store, graph)
    store.entries["new-student"].append(exam(score=.75, timestamp="2026-10-09T12:03:00"))

    result = collect_grade_evidence(proc, store, graph)

    assert len(proc.records) == 1
    assert proc.records[0].correct == 1 and proc.records[0].kp_scores == {1: .75}
    assert result["changed"] is True and result["updated_records"] == 1
    assert result["added_records"] == 0


def test_reimporting_same_formal_evidence_is_idempotent(graph):
    proc = DataProcessor(8)
    store = ReadOnlyStore({"new-student": [exam()]})
    collect_grade_evidence(proc, store, graph)
    before = copy.deepcopy(proc.to_dict())

    result = collect_grade_evidence(proc, store, graph)

    assert proc.to_dict() == before
    assert result["changed"] is False
    assert result["unchanged_records"] == 1
    assert result["added_records"] == result["updated_records"] == result["removed_records"] == 0


def test_immutable_snapshot_limits_kps_and_missing_graph_nodes_are_filtered(graph):
    proc = DataProcessor(8)
    entry = exam(kp_ids=(1, 8))
    entry["answer_records"][0].update(kp_ids=[1, 2, 8], kp_scores={"1": .3, "2": .99, "8": .9})
    entry["short_answer"][0]["kp_id"] = 3  # mutable/live metadata cannot replace the snapshot
    collect_grade_evidence(proc, ReadOnlyStore({"new-student": [entry]}), graph)

    assert proc.records[0].kp_ids == [1]
    assert proc.records[0].kp_scores == {1: .3}


def test_snapshot_without_declared_kps_cannot_inherit_generic_record_kps(graph):
    proc = DataProcessor(8)
    entry = exam()
    entry["question_snapshots"]["new-question"] = {"id": "new-question", "type": "programming"}
    collect_grade_evidence(proc, ReadOnlyStore({"new-student": [entry]}), graph)

    assert proc.records == []
    assert proc.student_map == proc.question_map == {}


def test_legacy_raw_record_without_snapshot_uses_only_explicit_graph_kps(graph):
    proc = DataProcessor(8)
    entry = exam(kp_ids=(2, 8))
    entry.pop("question_snapshots")
    entry.pop("short_answer")
    collect_grade_evidence(proc, ReadOnlyStore({"new-student": [entry]}), graph)

    assert proc.records[0].kp_ids == [2]
    assert proc.records[0].kp_scores == {2: .75}


@pytest.mark.parametrize("pending_kind", ["result_pending", "needs_review", "objective_review", "incomplete"])
def test_latest_pending_evidence_revokes_prior_same_exam_record(graph, pending_kind):
    proc = DataProcessor(8)
    store = ReadOnlyStore({"new-student": [exam()]})
    collect_grade_evidence(proc, store, graph)
    pending = exam(timestamp="2026-10-09T12:03:00")
    if pending_kind == "result_pending":
        pending["short_answer"][0].update(pending=True, overall=None, provisional_overall=.75)
    elif pending_kind == "needs_review":
        pending["needs_review"] = [{"question_id": "new-question", "reason": "教师待核"}]
    elif pending_kind == "objective_review":
        pending["short_answer"] = []
        pending["objective"] = {"results": [{"question_id": "new-question", "correct": 1,
                                             "score": 1., "max_score": 1., "needs_review": True}]}
    else:
        pending["short_answer"][0]["scoring_status"] = {"complete": False}
    store.entries["new-student"].append(pending)

    result = collect_grade_evidence(proc, store, graph)

    assert proc.records == []  # no fallback to older grade or stale raw answer_records
    assert "exam:session-1:new-student:new-question" not in proc._events
    assert result["removed_records"] == 1 and result["skipped_pending"] >= 1
    assert result["changed"] is True


def test_real_temporary_store_review_preserves_partial_ratio_without_store_write(tmp_path, graph):
    store = GradeStore(str(tmp_path))
    raw = exam(score=.1)
    raw["short_answer"][0].update(pending=True, overall=None, scoring_status={"complete": False})
    raw["short_answer"][0]["dimensions"] = {
        "D101": {"score": .1, "weight": 1., "kp_ids": [], "method": "llm"}}
    raw["needs_review"] = [{"question_id": "new-question"}]
    store.save_exam("new-student", raw, "session-1")
    assert store.apply_review_decision("new-student", "new-question", "partial", .75, "session-1")
    stored_before = copy.deepcopy(store.data)
    file_before = (tmp_path / "grade_records.json").read_bytes()
    proc = DataProcessor(8)

    collect_grade_evidence(proc, store, graph)

    assert len(proc.records) == 1
    assert proc.records[0].correct == 1
    assert proc.records[0].kp_scores == {1: .75}  # human score, not binary correctness or stale .1
    assert store.data == stored_before
    assert (tmp_path / "grade_records.json").read_bytes() == file_before


def test_raw_per_kp_continuous_scores_survive_binary_answer_label(graph):
    proc = DataProcessor(8)
    entry = exam(score=.75, kp_ids=(1, 2))
    entry["answer_records"][0]["kp_scores"] = {"1": .45, "2": .9}
    collect_grade_evidence(proc, ReadOnlyStore({"new-student": [entry]}), graph)

    assert proc.records[0].correct == 1
    assert proc.records[0].kp_scores == {1: .45, 2: .9}


def test_per_question_exam_evidence_is_not_replaced_by_practice_aggregate(graph):
    proc = DataProcessor(8)
    entry = exam(score=.25)
    entry["answer_records"] = []
    entry["mastery_by_question"] = {"new-question": {
        "1": {"kp_id": 1, "score": .25, "weight": 1., "source_dims": ["GRADE:new-question"]}}}
    entry["kp_mastery"] = {"1": {"kp_id": 1, "score": .95, "practice_count": 10}}
    collect_grade_evidence(proc, ReadOnlyStore({"new-student": [entry]}), graph)

    assert proc.records[0].kp_scores == {1: .25}


def test_persisted_dimensions_reconstruct_different_kp_scores_without_raw_record(graph):
    proc = DataProcessor(8)
    entry = exam(score=.75, kp_ids=(1, 2))
    entry["answer_records"] = []
    entry["short_answer"][0]["dimensions"] = {
        "D101": {"score": .2, "weight": 1., "kp_ids": [1], "method": "llm"},
        "D102": {"score": .8, "weight": 3., "kp_ids": [2], "method": "llm"},
    }
    collect_grade_evidence(proc, ReadOnlyStore({"new-student": [entry]}), graph)

    assert proc.records[0].correct == 1
    assert proc.records[0].kp_scores == pytest.approx({1: .2, 2: .8})


def test_objective_partial_grade_reconstructs_normalized_continuous_evidence(graph):
    proc = DataProcessor(8)
    entry = exam()
    entry["answer_records"] = []
    entry["short_answer"] = []
    entry["objective"] = {"results": [{"question_id": "new-question", "correct": 1,
                                        "score": 15., "max_score": 20., "needs_review": False}]}
    collect_grade_evidence(proc, ReadOnlyStore({"new-student": [entry]}), graph)

    assert proc.records[0].correct == 1
    assert proc.records[0].kp_scores == {1: .75}


def test_same_second_legacy_events_are_distinct_and_repeat_import_is_stable(graph):
    proc = DataProcessor(8)
    first = exam(session=None, score=.25)
    second = exam(session=None, score=.85)
    second["submitted_answers"]["new-question"] = "another submitted answer"
    third = copy.deepcopy(second)  # same timestamp and immutable fingerprint still represents a second attempt
    store = ReadOnlyStore({"new-student": [first, second, third]})

    collect_grade_evidence(proc, store, graph)
    event_ids = [r.event_id for r in proc.records]
    assert len(proc.records) == len(set(event_ids)) == 3
    assert all("2026-10-09T12:00:00" in event for event in event_ids)

    before = copy.deepcopy(proc.to_dict())
    result = collect_grade_evidence(proc, store, graph)
    assert proc.to_dict() == before
    assert result["unchanged_records"] == 3 and result["changed"] is False


def test_legacy_score_correction_keeps_immutable_event_identity(graph):
    proc = DataProcessor(8)
    entry = exam(session=None, score=.25)
    store = ReadOnlyStore({"new-student": [entry]})
    collect_grade_evidence(proc, store, graph)
    event_id = proc.records[0].event_id
    entry["short_answer"][0]["overall"] = .75
    entry["answer_records"][0].update(correct=1, kp_scores={"1": .75})

    result = collect_grade_evidence(proc, store, graph)

    assert len(proc.records) == 1
    assert proc.records[0].event_id == event_id
    assert proc.records[0].kp_scores == {1: .75}
    assert result["updated_records"] == 1 and result["added_records"] == 0


def test_only_pending_exams_do_not_claim_observed_provenance(graph):
    proc = seeded_processor()
    entry = exam()
    entry["needs_review"] = [{"question_id": "new-question"}]
    collect_grade_evidence(proc, ReadOnlyStore({"new-student": [entry]}), graph)

    assert proc.source_type == "synthetic"
    assert len(proc.records) == 1


@pytest.mark.parametrize("invalid_score", [float("nan"), float("inf"), -.1, 1.1, True, "0.75"])
def test_illegal_continuous_evidence_cannot_create_formal_record(graph, invalid_score):
    proc = DataProcessor(8)
    entry = exam()
    entry["answer_records"][0]["kp_scores"] = {"1": invalid_score}
    result = collect_grade_evidence(proc, ReadOnlyStore({"new-student": [entry]}), graph)
    assert proc.records == []
    assert proc.student_map == proc.question_map == {}
    assert result["skipped_invalid"] == 1


def test_missing_dimension_evidence_keeps_target_absent_instead_of_fabricating_zero(graph):
    proc = DataProcessor(8)
    entry = exam(kp_ids=(1, 2))
    entry["answer_records"] = []
    entry["short_answer"][0]["dimensions"] = {
        "D101": {"score": .75, "weight": 1., "kp_ids": [1], "method": "llm"},
        "D102": {"score": None, "weight": 1., "kp_ids": [2], "method": "llm"},
    }
    collect_grade_evidence(proc, ReadOnlyStore({"new-student": [entry]}), graph)
    assert proc.records[0].kp_ids == [1, 2]
    assert proc.records[0].kp_scores == {1: .75}


def test_malformed_pending_container_revokes_existing_event_without_mutating_store(graph):
    proc = DataProcessor(8)
    store = ReadOnlyStore({"new-student": [exam()]})
    collect_grade_evidence(proc, store, graph)
    latest = exam(timestamp="2026-10-09T12:03:00")
    latest["needs_review"] = {"question_id": "new-question"}
    store.entries["new-student"].append(latest)
    before = copy.deepcopy(store.entries)
    result = collect_grade_evidence(proc, store, graph)
    assert not proc.records and not proc._events
    assert store.entries == before
    assert result["skipped_invalid"] == result["removed_records"] == 1
