"""Board notes stay concise, grounded and behind actual narration progress."""
import copy
import json

import pytest

from tutor import dialogue, explainer
from tutor.board import ensure_script_board, evidence_code, evidence_notes, normalize_steps, utf16_length
from tutor.worked_solution import build_worked_solution


def notes(steps):
    return [item["text"] for step in steps for item in step["board_items"]]


def test_legacy_narration_is_never_a_board_fallback_and_normalizing_is_copy_only():
    lesson = {"source": "legacy", "steps": [
        {"type": "intro", "script": "咱们先看这道题，想一想应该从哪里开始？", "kp_ids": [12]},
        {"type": "example", "script": "口语讲稿里含有答案 a=2，但它不是独立板书。"},
    ], "evidence": {"score": 0}}
    original = copy.deepcopy(lesson)
    normalized = ensure_script_board(lesson)
    assert all(step["board_items"] == [] for step in normalized["steps"])
    assert normalized["steps"][1]["board_title"] == "解题步骤"
    assert [step["script"] for step in normalized["steps"]] == [step["script"] for step in lesson["steps"]]
    assert ensure_script_board(normalized) == normalized
    normalized["evidence"]["score"] = 100
    normalized["steps"][0]["kp_ids"].append(99)
    assert lesson == original


@pytest.mark.parametrize("offset", [None, 0, -1, True, "5", 1, 3, 9999])
def test_invalid_offsets_never_release_notes_early_or_split_a_surrogate(offset):
    script = "😀先算。再算。"
    normalized = normalize_steps([{"type": "example", "script": script,
        "board_items": [{"text": "25 / 3 = 8", "kind": "text", "reveal_after": offset}]}])[0]
    assert normalized["board_items"][0]["reveal_after"] == utf16_length(script)
    assert utf16_length(script) == len(script) + 1


def test_explicit_whole_sentence_anchor_uses_utf16_and_note_order_cannot_rewind():
    script = "😀先算。再算。"
    first_end = utf16_length("😀先算。")
    end = utf16_length(script)
    step = normalize_steps([{"script": script, "board_items": [
        {"text": "第一句已讲完", "kind": "text", "reveal_after": first_end},
        {"text": "完整结论", "kind": "text", "reveal_after": end},
        {"text": "结论附注", "kind": "text", "reveal_after": first_end},
    ]}])[0]
    assert [item["reveal_after"] for item in step["board_items"]] == [first_end, end, end]


def test_trailing_whitespace_is_not_an_unreachable_default_audio_anchor():
    script = "结论。\n  "
    step = normalize_steps([{"script": script, "board_items": [
        {"text": "a = 2"}, {"text": "整数结果", "reveal_after": utf16_length(script)},
    ]}])[0]
    assert step["script"] == script
    assert all(item["reveal_after"] == 3 for item in step["board_items"])


def test_malformed_notes_are_discarded_instead_of_clipping_or_rendering_objects():
    step = normalize_steps([{"type": [], "script": "这是口述。", "board_title": {},
        "board_items": [None, {"text": "x", "kind": []}, {"text": {}},
                        {"text": "x" * 401}, {"text": "int i = 0;\ni++;", "kind": "code"}]}])[0]
    assert step["board_title"] == "解题步骤"
    assert step["board_items"] == [{
        "text": "int i = 0;\ni++;", "kind": "code", "reveal_after": utf16_length(step["script"])}]
    assert normalize_steps([{"script": " ", "board_items": [{"text": "a = 2"}]}])[0]["board_items"] == []


def test_local_arithmetic_produces_actual_board_calculations_without_spoken_prose():
    context = {"question_text": "若 a 是 int 型，a = 25 / 3 % 3 后 a 的值是 ______。", "kp_ids": [12]}
    result = explainer.generate_script(question_text=context["question_text"], evidence_context=context)
    assert result["source"] == "local_rule"
    steps = result["steps"]
    board = notes(steps)
    assert "a = (25 / 3) % 3" in board
    assert "25 / 3 = 8" in board and "8 % 3 = 2" in board and "a = 2" in board
    assert board.index("25 / 3 = 8") < board.index("8 % 3 = 2") < board.index("a = 2")
    cards = [step for step in steps if step["board_items"]]
    assert [step["board_title"] for step in cards] == ["运算分组", "整数除法", "取余运算", "赋值结果"]
    assert "/ 与 % 同级，左结合" in board and "整数商向零截断" in board
    assert all(len(step["board_items"]) <= 2 for step in cards)
    assert steps[0]["board_items"] == [] and "想一想" in steps[0]["script"]
    assert not any(word in "\n".join(board) for word in ("咱们", "想一想", "棋子", "先不急着"))
    assert all(item["reveal_after"] == utf16_length(step["script"])
               for step in steps for item in step["board_items"])


def test_other_expressions_keep_trace_calculations_without_extra_rule_cards():
    result = build_worked_solution({"question_text": "int a = 2 + 3 * 4;"})
    steps = result["steps"]
    cards = [step for step in steps if step["board_items"]]
    assert len(cards) == 4
    assert "3 * 4 = 12" in notes(steps) and "2 + 12 = 14" in notes(steps)
    assert "*、/、% 的优先级高于 +、-" in notes(steps)
    assert notes(steps)[-1] == "a = 14"
    assert all(step["board_items"] == [] for step in steps if step["board_title"] in {"操作数类型", "优先级"})


def test_condensed_local_board_retains_pending_review_warning():
    context = {"question_text": "int a = 25 / 3 % 3;", "grading": {"needs_review": True}}
    result = explainer.generate_script(question_text=context["question_text"], evidence_context=context)
    cards = [step for step in result["steps"] if step["board_items"]]
    assert len(cards) == 5 and cards[0]["board_title"] == "评分状态"
    assert "已有评分待教师复核" in notes(result["steps"])


def test_negative_arithmetic_and_conflicting_reference_preserve_original_evidence():
    context = {"question_text": "int a = -7 / 3 % 2;", "reference_answer": "1",
               "grading": {"score": 1, "needs_review": True}}
    original = copy.deepcopy(context)
    result = build_worked_solution(context)
    board = notes(result["steps"])
    assert "-7 / 3 = -2" in board and "-2 % 2 = 0" in board and "a = 0" in board
    assert "本地推导：0；已有参考：1" in board
    assert result["reference_conflict"] is True and context == original


def test_model_parser_keeps_independent_notes_and_guards_bad_anchors():
    script = "咱们先看第一次循环。变量 i 变成 1。"
    raw = json.dumps({"steps": [{"type": "example", "script": script,
        "board_title": "第一次循环", "board_items": [
            {"text": "i = 1", "kind": "text", "reveal_after": 1},
            {"text": "i++;", "kind": "code"},
        ]}]}, ensure_ascii=False)
    step = explainer._parse_llm_steps(raw, [9])[0]
    assert step["script"] == script and step["board_title"] == "第一次循环"
    assert [item["text"] for item in step["board_items"]] == ["i = 1", "i++;"]
    assert all(item["reveal_after"] == utf16_length(script) for item in step["board_items"])
    legacy = explainer._parse_llm_steps('{"steps":[{"script":"咱们看这段旧模型回答。"}]}', [])
    assert legacy[0]["board_items"] == []


def test_model_prompt_requests_both_narration_and_concise_board_with_safe_default():
    class Teacher:
        def is_available(self):
            return True

        def _chat(self, system, user):
            self.system = system
            return '{"steps":[{"type":"example","script":"第一次访问零。","board_title":"循环跟踪","board_items":[{"text":"下标：0","kind":"text"}]}]}'

    teacher = Teacher()
    result = explainer.generate_script(question_text="跟踪循环的下标变化", llm_client=teacher)
    assert result["source"] == "llm"
    assert "不能复用或截短 script" in teacher.system and "UTF-16" in teacher.system
    assert "不要猜测字符位置" in teacher.system and "语音完成后整条出现" in teacher.system
    assert "最多 5 组核心板书" in teacher.system and "口述 steps 可以更多" in teacher.system
    assert "一组变量跟踪表" in teacher.system and "不能提前显示后续变量值" in teacher.system
    assert "必须保留各轮的关键中间值" in teacher.system
    assert "本步及此前已经讲过的各轮结果" in teacher.system
    assert "咱们先看" in teacher.system  # Spoken style remains conversational.
    assert notes(result["steps"]) == ["下标：0"]


def test_preset_notes_use_structured_rules_and_keep_intro_and_confirmation_empty(monkeypatch):
    preset = {"name": "循环", "concept": "先判断条件，再执行循环体。", "key_points": ["循环后检查 i。"],
              "common_mistakes": ["漏掉最后一次有效下标。"],
              "example": {"stem": "i 从 0 开始，访问哪些下标？", "analysis": "下标依次为 0、1、2。结束时 i=3。",
                          "answer": "0、1、2"}}
    original = copy.deepcopy(preset)
    monkeypatch.setattr(explainer, "get_preset_script", lambda _: preset)
    steps = explainer.build_preset_steps(9)
    assert steps[0]["board_items"] == [] and steps[-1]["board_items"] == []
    assert "先判断条件，再执行循环体" in notes(steps)
    assert "下标依次为 0、1、2" in notes(steps) and "0、1、2" in notes(steps)
    assert not any("咱们" in item for item in notes(steps))
    assert preset == original


def test_offline_evidence_keeps_complete_code_and_reference_after_working(monkeypatch):
    monkeypatch.setattr(dialogue, "get_preset_script", lambda _: None)
    code = "int i = 0;\nwhile (i < 3) i++;"
    context = {"question_text": "循环结束时 i 的值？", "analysis": "变量从 0 递增。\n" +
               "\x60\x60\x60c\n" + code + "\n\x60\x60\x60\n条件为假时 i=3。",
               "reference_answer": "3", "student_answer": "2", "grading": {"reason": "少算一次递增"}}
    original = copy.deepcopy(context)
    steps = dialogue.offline_steps(context)
    example = next(step for step in steps if step["type"] == "example")
    assert example["code"] == code
    assert any(item["kind"] == "code" and item["text"] == code for item in example["board_items"])
    assert "变量从 0 递增" in notes(steps)
    assert notes(steps).index("条件为假时 i=3") < notes(steps).index("3")
    assert steps[0]["board_items"] == [] and steps[-1]["board_items"] == []
    assert context == original


@pytest.mark.parametrize("language", ["C", "CPP", "c++", "", "Python", "javascript"])
def test_fenced_code_languages_never_leak_into_prose_and_only_c_is_recognized(language):
    code = "int i = 0;\ni++;"
    source = "变量初值为 0。\n\x60\x60\x60" + language + "\n" + code + "\n\x60\x60\x60\n结束时 i=1。"
    assert evidence_notes(source) == ["变量初值为 0", "结束时 i=1"]
    assert evidence_code(source) == (code if language.lower() in {"", "c", "cpp", "c++"} else None)


def test_recognized_code_after_an_unsupported_fence_does_not_start_at_previous_closing_fence():
    source = "\x60\x60\x60python\nprint(1)\n\x60\x60\x60\n说明文字。\n\x60\x60\x60C\nint i = 1;\n\x60\x60\x60"
    assert evidence_code(source) == "int i = 1;"
    assert evidence_notes(source) == ["说明文字"]
