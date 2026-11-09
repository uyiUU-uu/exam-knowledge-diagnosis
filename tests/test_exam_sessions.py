"""考试会话隔离的回归测试。"""
from utils.exam_sessions import ExamSessionStore
from utils.grade_store import GradeStore


def test_session_store_creates_and_updates_status(tmp_path):
    store = ExamSessionStore(str(tmp_path))
    session = store.create("期中考试")
    assert session["id"].startswith("exam_")
    assert store.get(session["id"])["status"] == "grading"
    store.set_status(session["id"], "diagnosed")
    assert store.get(session["id"])["status"] == "diagnosed"


def test_session_store_lists_recent_updated_first(tmp_path):
    store = ExamSessionStore(str(tmp_path))
    old = store.create("第一次考试")
    new = store.create("第二次考试")
    store.data["sessions"][old["id"]]["updated_at"] = "2999-01-01T00:00:00"

    sessions = store.list()

    assert sessions[0]["id"] == old["id"]
    assert {s["id"] for s in sessions[:2]} == {old["id"], new["id"]}


def test_grade_records_are_isolated_by_exam_session(tmp_path):
    store = GradeStore(str(tmp_path))
    raw = {"objective": {}, "programming": [], "short_answer": [],
           "kp_mastery": {}, "needs_review": []}
    store.save_exam("S001", raw, "exam_a")
    store.save_exam("S001", raw, "exam_b")
    assert store.get_exam("S001", "exam_a")["session_id"] == "exam_a"
    assert list(store.get_session_exams("exam_b")) == ["S001"]


def test_practice_result_updates_session_mastery_only(tmp_path):
    store = GradeStore(str(tmp_path))
    raw = {"objective": {}, "programming": [], "short_answer": [],
           "kp_mastery": {"45": {"score": 0.4}}, "needs_review": []}
    store.save_exam("S001", raw, "exam_a")
    store.save_exam("S001", raw, "exam_b")

    update = store.apply_practice_result("exam_a", "S001", 45, True, "Q027")

    assert update["old_score"] == 0.4
    assert update["new_score"] > update["old_score"]
    changed = store.get_exam("S001", "exam_a")["kp_mastery"]["45"]
    untouched = store.get_exam("S001", "exam_b")["kp_mastery"]["45"]
    assert changed["baseline_score"] == 0.4
    assert changed["practice_count"] == 1
    assert untouched["score"] == 0.4
