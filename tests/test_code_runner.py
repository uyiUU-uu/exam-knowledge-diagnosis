from grading.code_runner import judge
def test_runner_never_executes_locally(monkeypatch):
    monkeypatch.setenv("CODE_RUNNER_ENABLED", "false")
    result=judge("int main(){return 0;}", [])
    assert result["executed"] is False and "宿主机" in result["reason"]
