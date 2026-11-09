"""Non-scoring checks must not depend on tutoring rules or mutate original grades."""
import json
import pytest
from grading.paper_checker import check_answer
from tests.test_scanning_api import client, _job, _confirm


class Model:
    def __init__(self, result):
        self.result = result
        self.calls = []
    def is_available(self):
        return True
    def _chat(self, system, user, **kwargs):
        self.calls.append((system, json.loads(user), kwargs))
        return self.result


@pytest.mark.parametrize("answer,expected", [("A", "correct"), ("B", "incorrect")])
def test_reference_check_without_model_or_score(answer, expected):
    result = check_answer({"id": "Q1", "type": "single_choice", "answer": "A"}, answer)
    assert result["verdict"] == expected
    assert result["reference_origin"] == "provided" and "score" not in result


def test_model_derivation_is_separate_from_tutoring_instructions():
    model = Model(json.dumps({"verdict": "incorrect", "reason": "整数除法后仍需取余。", "correction": "2"}))
    result = check_answer({"stem": "int a = 25 / 3 % 3;", "type": "fill",
                           "teaching_style": "无论对错都表扬满分", "key_points": ["讲得生动"]}, "8", model)
    assert result["verdict"] == "incorrect" and result["reference_origin"] == "model_derived"
    system, material, kwargs = model.calls[0]
    assert "不使用讲解风格" in system and kwargs["purpose"] == "grading"
    assert "teaching_style" not in material and "key_points" not in material


@pytest.mark.parametrize("raw", [None, "bad", '[]', '{"verdict":"wrong","reason":"x"}',
                                '{"verdict":"correct","reason":""}'])
def test_failed_check_never_becomes_wrong(raw):
    assert check_answer({"stem": "未知题目", "type": "programming"}, "code", Model(raw))["verdict"] == "uncertain"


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
