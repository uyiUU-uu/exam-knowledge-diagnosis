from utils.grade_store import GradeStore


def test_class_code_failure_stats_aggregates_summaries(tmp_path):
    store=GradeStore(str(tmp_path))
    store.save_exam("S1", {"programming":[{"question_id":"P1","sandbox":{"enabled":True,"failure_types":["timeout","wrong_answer"]}}]})
    assert store.class_code_failure_stats()["failure_types"] == {"timeout":1,"wrong_answer":1}
