"""非判分的作答核对：只用参考答案与确定性规则，不凭空推导对错。"""
import pytest
from grading.paper_checker import check_answer
from tests.test_scanning_api import client, _job, _confirm


@pytest.mark.parametrize("answer,expected", [("A", "correct"), ("B", "incorrect")])
def test_reference_check_without_model_or_score(answer, expected):
    result = check_answer({"id": "Q1", "type": "single_choice", "answer": "A"}, answer)
    assert result["verdict"] == expected
    assert result["reference_origin"] == "provided" and "score" not in result


def test_fill_reference_is_compared_deterministically():
    result = check_answer({"id": "Q2", "type": "fill", "answer": "8"}, "8")
    assert result["verdict"] == "correct"
    assert check_answer({"id": "Q2", "type": "fill", "answer": "8"}, "9")["verdict"] == "incorrect"


@pytest.mark.parametrize("question", [
    {"id": "P1", "type": "programming", "stem": "求阶乘"},
    {"id": "P2", "type": "short_answer", "stem": "指针与数组的区别"},
    {"id": "P3", "type": "single_choice", "stem": "int 是多少位"},   # 无参考答案
])
def test_unverifiable_questions_stay_uncertain(question):
    """没有可核对依据时明确返回 uncertain，绝不猜错、不给分。"""
    result = check_answer(question, "student answer")
    assert result["verdict"] == "uncertain"
    assert result["reason"]
    assert "score" not in result


def test_unreadable_answer_is_uncertain():
    result = check_answer({"id": "Q3", "type": "fill", "answer": "8", "stem": "int a[?];"}, "8")
    assert result["verdict"] == "uncertain"
    assert "无法辨认" in result["reason"]


def test_correctness_exam_accepts_no_reference_no_points_no_knowledge_mapping(client):
    question = {"id": "PAPER1", "type": "fill", "stem": "int a = 25 / 3 % 3;"}
    created = client.post("/api/scan/exams", json={"name": "原卷纠错", "assessment_mode": "correctness", "questions": [question]})
    assert created.status_code == 200, created.text
    job = _job(client, created.json()["id"])
    result = client.post(f"/api/scan/jobs/{job['id']}/confirm", json=_confirm(job))
    assert result.status_code == 200, result.text
    done = client.get(f"/api/scan/jobs/{job['id']}").json()
    assert done["status"] == "done", done
    report = done["result"]["reports"][0]
    assert report["objective"]["results"][0]["score"] is None
    assert report["question_snapshots"]["PAPER1"]["checking"]["verdict"] == "uncertain"
    assert report["kp_mastery"] == {} and report["answer_records"] == []


def test_correctness_reference_result_survives_storage(client):
    question = {"id": "PAPER1", "type": "single_choice", "stem": "int 是什么类型？", "answer": "A"}
    created = client.post("/api/scan/exams", json={"name": "原卷纠错", "assessment_mode": "correctness", "questions": [question]}).json()
    job = _job(client, created["id"])
    client.post(f"/api/scan/jobs/{job['id']}/confirm", json=_confirm(job))
    done = client.get(f"/api/scan/jobs/{job['id']}").json()
    report = done["result"]["reports"][0]
    assert report["question_snapshots"]["PAPER1"]["checking"]["verdict"] == "correct"
    assert report["objective"]["results"][0]["correct"] == 1
    assert report["objective"]["results"][0]["score"] is None
