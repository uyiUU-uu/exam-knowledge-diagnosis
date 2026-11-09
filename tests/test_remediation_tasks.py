from utils.remediation_tasks import RemediationTasks


def test_teacher_stats_reports_unfinished(tmp_path):
    tasks=RemediationTasks(str(tmp_path / "tasks.json"))
    tasks.start("S1", {"baseline":["Q1"],"training":["Q2"],"posttest":["Q3"],"failure_types":["timeout"]})
    assert tasks.teacher_stats()["created"] == 1
    assert tasks.teacher_stats()["unfinished_students"][0]["student_id"] == "S1"
