"""New narration is conversational without losing C semantics or saved evidence."""
import copy
import json

from tutor import dialogue, explainer
from tutor.worked_solution import build_worked_solution


class CapturingTeacher:
    def __init__(self, result=None):
        self.prompt = None
        self.result = result or json.dumps({"steps": [
            {"type": "intro", "script": "咱们先想一想，循环从哪个下标开始？"},
            {"type": "example", "script": "第一次访问下标零。"},
        ]}, ensure_ascii=False)

    def is_available(self):
        return True

    def _chat(self, system, user):
        self.prompt = system, user
        return self.result


def test_new_model_lesson_guides_before_conclusion_and_keeps_c_analogy_boundaries():
    teacher = CapturingTeacher()
    explainer.generate_script(question_text="跟踪 for 循环访问的下标", llm_client=teacher)
    system, user = teacher.prompt
    assert "先提出一个紧贴本题的小问题" in system
    assert "结论放在推导之后" in system
    assert "类比必须符合 C 语义" in system
    assert "约十秒" in system and "不承诺固定时长" in system
    assert "不输出 SSML" in system and "舞台指令" in system
    assert "不要宣称发生了真实手势" in system
    assert "for 循环" in user


def test_saved_analysis_is_still_verbatim_but_does_not_replace_model_opening_question():
    context = {"question_text": "循环访问哪些下标？", "analysis": "访问 0、1、2。结束时 i=3。",
               "reference_answer": "0、1、2", "grading": {"score": 3}}
    original = copy.deepcopy(context)
    teacher = CapturingTeacher()
    result = explainer.generate_script(question_text=context["question_text"],
        evidence_context=context, llm_client=teacher)
    assert result["steps"][0]["type"] == "intro"
    assert "想一想" in result["steps"][0]["script"]
    assert result["steps"][1]["script"].endswith(context["analysis"])
    assert context == original


def test_local_current_question_models_whole_groups_then_remainder_without_early_answer():
    context = {"question_text": "int a = 25 / 3 % 3;", "kp_ids": [12]}
    result = build_worked_solution(context)
    steps = result["steps"]
    text = "\n".join(step["script"] for step in steps)
    assert "想一想" in steps[0]["script"] and "a = 2" not in steps[0]["script"]
    assert "25 想象成棋子的颗数" in text
    assert "每 3 颗分一组" in text
    assert "剩下的数量，不是完整组数" in text
    assert "不是因为左侧变量是 int" in text
    assert text.index("25 / 3 = 8") < text.index("8 % 3 = 2") < text.index("赋值后 a = 2")
    assert "四舍五入" in text and "不表示执行过编译测试" in text
    assert "左结合（从左向右分组）" in text
    assert "不是在给所有 C 表达式规定求值先后" in text
    assert "[停顿" not in text and "<speak" not in text


def test_negative_division_does_not_use_nonnegative_grouping_analogy():
    result = build_worked_solution({"question_text": "int a = -7 / 3 % 2;"})
    assert result["value"] == 0
    text = "\n".join(step["script"] for step in result["steps"])
    assert "向零截断" in text and "-7 / 3 = -2" in text
    assert "棋子" not in text


def test_local_new_lesson_retains_confirmed_grading_reason_after_working_without_regrading():
    context = {"question_text": "int a = 25 / 3 % 3;", "student_answer": "8", "reference_answer": "2",
               "grading": {"score": 0, "reason": "未继续计算求余部分。"}}
    original = copy.deepcopy(context)
    result = explainer.generate_script(question_text=context["question_text"], evidence_context=context)
    text = "\n".join(step["script"] for step in result["steps"])
    assert text.index("8 % 3 = 2") < text.index("本题已有批改依据")
    assert context["grading"]["reason"] in text and "不由这段讲解重新判分" in text
    assert context == original


def test_preset_example_teaches_working_before_reference_without_mutating_asset(monkeypatch):
    preset = {"name": "循环", "concept": "先判断条件，再执行循环体。", "key_points": ["结束后再看变量。"],
              "example": {"stem": "i从0开始，何时结束？", "analysis": "i依次为0、1、2，条件不满足时停止。", "answer": "3"}}
    before = copy.deepcopy(preset)
    monkeypatch.setattr(explainer, "get_preset_script", lambda _: preset)
    steps = explainer.build_preset_steps(9)
    text = "\n".join(step["script"] for step in steps)
    assert "想一想" in steps[0]["script"]
    assert text.index(preset["example"]["analysis"]) < text.index("参考结论是：3")
    assert preset == before


def test_offline_saved_analysis_precedes_answer_bearing_grading_reason(monkeypatch):
    monkeypatch.setattr(dialogue, "get_preset_script", lambda _: None)
    context = {"question_text": "循环访问哪些下标？", "student_answer": "0、1",
               "analysis": "先从0起步，逐次递增到2，条件不满足后停止。", "reference_answer": "0、1、2",
               "grading": {"score": 1, "reason": "漏掉下标2"}}
    before = copy.deepcopy(context)
    text = "\n".join(step["script"] for step in dialogue.offline_steps(context))
    assert text.index(context["analysis"]) < text.index("你的原始作答") < text.index("批改依据")
    assert "漏掉下标2" in text and "0、1、2" in text
    assert context == before


def test_legacy_and_interrupt_followups_share_short_spoken_style_without_editing_saved_script():
    context = {"question_text": "循环如何结束？", "reference_answer": "条件为假时结束"}
    script = {"steps": [{"type": "intro", "script": "旧版已保存讲稿。"}]}
    original = copy.deepcopy(script)
    teacher = CapturingTeacher("条件为假时结束。")
    dialogue.answer_followup(context, [], "为什么停止？", teacher)
    assert "若学生问的是某一步，不重讲整道题" in teacher.prompt[0]
    assert "不强行设问" in teacher.prompt[0]
    system, _ = dialogue.followup_prompt(context, [], "为什么停止？", script)
    assert "符合 C 语义的生活类比" in system and "舞台指令" in system
    assert "不强行设问" in system
    assert script == original


def test_error_followup_keeps_grading_evidence_despite_later_initial_narration_order(monkeypatch):
    monkeypatch.setattr(dialogue, "get_preset_script", lambda _: {
        "concept": "循环要检查条件。", "key_points": ["第一条通用规则", "第二条通用规则", "第三条通用规则"]})
    context = {"question_text": "循环访问哪些下标？", "student_answer": "A", "kp_ids": [12],
               "reference_answer": "B", "grading": {"reason": "访问了非法下标，导致下标越界。"}}
    result = dialogue.answer_followup(context, [], "我错在哪？", None)
    assert "下标越界" in result["text"] and "原始作答" in result["text"]


def test_continue_remains_short_bridge_instead_of_restarting_guided_questions():
    script = {"steps": [{"script": "保留的旧讲稿。"}]}
    system, _ = dialogue.followup_prompt({"question_text": "循环"}, [], "继续", script, intent="continue")
    assert "1 到 3 句自然衔接" in system
    assert "不要再提确认理解的问题" in system
    assert "先提出一个紧贴本题的小问题" not in system
