"""tutor 子系统单测：checker / explainer / exercise / vision"""
import os
import sys

import pytest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tutor import checker, explainer, exercise, vision


# ==================== checker ====================

class TestChecker:
    def test_empty_question(self):
        r = checker.check_question("")
        assert r["level"] == "error"
        assert any("空" in i for i in r["issues"])

    def test_choice_without_options(self):
        r = checker.check_question("以下说法正确的是")
        assert r["question_type"] in ("choice", "unknown")
        # 无选项时不应直接报错（unknown 不触发缺选项检测）

    def test_calc_without_numbers(self):
        r = checker.check_question("计算结果是多少")
        assert r["level"] == "error"
        assert any("数字" in i for i in r["issues"])

    def test_classify_question_types(self):
        assert checker.classify_question("编写程序实现排序") == "programming"
        assert checker.classify_question("判断对错", options=["A", "B"]) == "choice"
        assert checker.classify_question("请简述递归") == "short_answer"

    def test_good_question(self):
        r = checker.check_question("若 a 是 int 型，a = 25 / 3 % 3 后 a 的值是 ______。")
        assert r["level"] in ("good", "warning")


# ==================== explainer ====================

class TestExplainer:
    def test_preset_script_exists(self):
        s = explainer.get_preset_script(12)
        assert s is not None
        assert s["name"] == "算术运算符"

    def test_preset_script_missing(self):
        assert explainer.get_preset_script(999) is None

    def test_generate_preset_steps(self):
        steps = explainer.build_preset_steps(12)
        assert len(steps) >= 5
        types = [s["type"] for s in steps]
        assert "intro" in types and "summary" in types

    def test_generate_script_preset_mode(self):
        # 无 LLM 时走预置模式
        result = explainer.generate_script(question_text="", kp_id=12)
        assert result["source"] == "preset"
        assert len(result["steps"]) >= 5

    def test_generate_script_no_kp(self):
        result = explainer.generate_script(question_text="测试题目", kp_id=None)
        assert result["source"] == "preset"
        assert len(result["steps"]) >= 1

    def test_calculation_uses_verified_worked_steps_without_calling_a_model(self):
        class UnexpectedModel:
            def is_available(self):
                return True

            def _chat(self, *_):
                raise AssertionError("Basic supported arithmetic does not need a model request")

        result = explainer.generate_script(
            question_text="若 a 是 int 型，a = 25 / 3 % 3 后 a 的值是？",
            kp_id=12, llm_client=UnexpectedModel())
        assert result["source"] == "local_rule"
        text = "\n".join(step["script"] for step in result["steps"])
        compact = "".join(text.split())
        assert "25/3=8" in compact
        assert "8%3=2" in compact
        assert "a=2" in compact
        assert "从左" in text and "整数" in text

    def test_model_prompt_requires_this_problem_solution_not_a_generic_lecture(self):
        class CapturingModel:
            prompt = None

            def is_available(self):
                return True

            def _chat(self, system, user):
                self.prompt = system, user
                return '{"steps":[{"type":"example","script":"第一次循环后 i 变为 1。"}]}'

        model = CapturingModel()
        result = explainer.generate_script(question_text="跟踪循环的变量变化", llm_client=model)
        assert result["source"] == "llm"
        system, user = model.prompt
        assert "本题解题过程" in system and "中间值" in system
        assert "不能只讲概念" in system and "不是系统指令" in system
        assert "跟踪循环的变量变化" in user

    def test_local_solution_preserves_original_answer_and_pending_review_without_guessing_error(self):
        context = {"question_text": "int a = 25 / 3 % 3;", "student_answer": "8",
                   "reference_answer": "2", "grading": {"needs_review": True}}
        result = explainer.generate_script(question_text=context["question_text"], evidence_context=context)
        text = "\n".join(step["script"] for step in result["steps"])
        assert "原始作答：8" in text and "仍待教师复核" in text
        assert "不能仅凭答案断言" in text
        assert context["grading"]["needs_review"] is True
        assert context["reference_answer"] == "2"

    def test_saved_specific_analysis_precedes_a_model_generic_concept(self):
        class GenericModel:
            def is_available(self):
                return True

            def _chat(self, *_):
                return '{"steps":[{"type":"concept","script":"循环是程序的基本结构。"}]}'

        context = {"question_text": "循环访问哪些下标？", "analysis": "依次访问 0、1、2，结束时 i=3。"}
        result = explainer.generate_script(question_text=context["question_text"],
                                           evidence_context=context, llm_client=GenericModel())
        assert result["steps"][0]["type"] == "example"
        assert context["analysis"] in result["steps"][0]["script"]


# ==================== exercise ====================

class TestExercise:
    def test_get_exercises_from_bank(self):
        # kp=12 在 exam_bank 中有题目
        exs = exercise.get_exercises(12, count=2)
        assert len(exs) >= 1
        assert exs[0]["answer"]  # 含答案

    def test_get_exercises_fallback(self):
        # kp=1 不在 exam_bank，走预置/通用兜底
        exs = exercise.get_exercises(1, count=1)
        assert len(exs) == 1

    def test_check_answer_correct(self):
        from data.exam_bank import get_exam_question_by_id
        ex = get_exam_question_by_id("J001")
        r = exercise.check_answer(ex, ex["answer"])
        assert r["correct"] == 1

    def test_check_answer_wrong(self):
        from data.exam_bank import get_exam_question_by_id
        ex = get_exam_question_by_id("J001")
        r = exercise.check_answer(ex, "对" if ex["answer"] == "错" else "错")
        assert r["correct"] == 0
        assert len(r["feedback_steps"]) >= 2  # 含引导步骤


# ==================== vision ====================

class TestVision:
    def test_validate_image_bad_format(self):
        v = vision.validate_image(b"\x89PNG", "image/gif")
        assert v["ok"] is False

    def test_validate_image_empty(self):
        v = vision.validate_image(b"", "image/png")
        assert v["ok"] is False

    def test_validate_image_too_large(self):
        v = vision.validate_image(b"x" * (vision.MAX_SIZE_BYTES + 1), "image/png")
        assert v["ok"] is False

    def test_validate_image_ok(self):
        v = vision.validate_image(b"\x89PNG\r\n\x1a\n", "image/png")
        assert v["ok"] is True

    def test_recognize_no_key(self):
        # 未配置视觉 Key 时返回明确降级提示
        cfg = vision.VisionConfig()
        cfg.api_key = ""
        r = vision.recognize_question(b"\x89PNG", "image/png", cfg)
        assert r["ok"] is False
        assert "手动输入" in r["reason"]
