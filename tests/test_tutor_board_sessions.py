"""Saved lessons gain boards without changing narration, evidence or disk on read."""
import copy
import json

from tutor.explainer import generate_script
from tutor.session_store import TutorSessions


QUESTION = "若 a 是 int 型，a = 25 / 3 % 3 后 a 的值是多少？"


def test_legacy_rule_session_restores_verified_board_without_rewriting_disk(tmp_path):
    store = TutorSessions(str(tmp_path))
    script = generate_script(question_text=QUESTION, kp_ids=[9])
    expected_script = copy.deepcopy(script)
    for step in script["steps"]:
        step.pop("board_title", None)
        step.pop("board_items", None)
    legacy = {"id": "a" * 32, "owner": "teacher", "created_at": "2026-10-10",
              "context": {"question_text": QUESTION, "grading": {"correct": 0}},
              "script": script, "messages": [{"role": "user", "text": "为什么？"}]}
    saved = tmp_path / (legacy["id"] + ".json")
    saved.write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
    before = saved.read_bytes()

    loaded = store.get(legacy["id"])

    assert saved.read_bytes() == before
    assert loaded["context"] == legacy["context"]
    assert loaded["messages"] == legacy["messages"]
    assert [s["script"] for s in loaded["script"]["steps"]] == [s["script"] for s in script["steps"]]
    assert [s["board_items"] for s in loaded["script"]["steps"]] == [s["board_items"] for s in expected_script["steps"]]
    board = "\n".join(item["text"] for step in loaded["script"]["steps"] for item in step["board_items"])
    assert "25 / 3 = 8" in board and "8 % 3 = 2" in board and "a = 2" in board


def test_unknown_legacy_narration_is_not_copied_into_board(tmp_path):
    store = TutorSessions(str(tmp_path))
    script = {"source": "llm", "steps": [{"type": "example", "script": "咱们先看。你想一想应该怎样解题？"}]}
    original = copy.deepcopy(script)
    created = store.create("teacher", {"question_text": "旧题目"}, script)

    loaded = store.get(created["id"])

    assert script == original
    assert loaded["script"]["steps"][0]["script"] == original["steps"][0]["script"]
    assert loaded["script"]["steps"][0]["board_items"] == []
    assert "咱们" not in loaded["script"]["steps"][0]["board_title"]


def test_unmatched_legacy_rule_step_keeps_its_original_narration(tmp_path):
    store = TutorSessions(str(tmp_path))
    script = {"source": "local_rule", "kp_ids": [],
              "steps": [{"type": "example", "script": "这是手工修改过的旧讲稿。"}]}
    created = store.create("teacher", {"question_text": QUESTION}, script)
    assert created["script"]["steps"][0]["script"] == script["steps"][0]["script"]
    assert created["script"]["steps"][0]["board_items"] == []
