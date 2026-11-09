from data.exam_bank import get_exam_question_by_id


def test_programming_questions_have_multiple_hidden_cases():
    for qid in ("P001", "P002", "P003"):
        cases = get_exam_question_by_id(qid)["test_cases"]
        assert len(cases) >= 2
        assert all("input" in case and "expected_output" in case for case in cases)
