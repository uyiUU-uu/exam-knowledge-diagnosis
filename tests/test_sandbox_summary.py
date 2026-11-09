from grading.grader import Grader


def test_programming_result_exposes_safe_sandbox_evidence(monkeypatch):
    monkeypatch.setattr("grading.code_runner.judge", lambda *_: {
        "executed": True, "passed": False, "reason": "", "cases": [
            {"passed": False, "actual": "secret actual", "expected": "secret expected"}]})
    report = Grader().grade_submission("S1", {"P003": "int main(){return 0;}"})
    sandbox = report["programming"][0]["sandbox"]
    assert sandbox["executed"] is True
    assert sandbox["case_results"] == [{"number": 1, "passed": False, "failure_type": None}]
    assert "actual" not in str(sandbox) and "expected" not in str(sandbox)
