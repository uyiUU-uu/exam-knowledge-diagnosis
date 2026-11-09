from utils.code_remediation import build_plan
def test_remediation_plan_has_stages():
    plan=build_plan(["wrong_answer"])
    assert plan["kp_ids"] and plan["baseline"] and plan["training"]
