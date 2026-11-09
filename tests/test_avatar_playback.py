import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("avatar_control", Path(__file__).resolve().parents[1] / "local_avatar_runtime/control.py")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def test_real_start_and_end_are_required():
    p = MODULE.Playback()
    p.accept(0, "first")
    assert p.snapshot()["status"] == "preparing"
    assert not p.snapshot()["speaking"]
    assert p.notify({"status": "start", "generation": 0, "utterance_id": "first", "duration_ms": 1500})
    assert p.snapshot()["speaking"]
    assert p.notify({"status": "end", "generation": 0, "utterance_id": "first"})
    assert p.snapshot()["status"] == "ended"
    assert p.snapshot()["duration_ms"] == 1500


def test_real_boundaries_are_bound_to_utterance_and_do_not_survive_interrupt():
    p=MODULE.Playback()
    p.accept(0,"first")
    timing={"name":"word","char_index":2,"length":1,"audio_offset_ms":700}
    p.notify({"status":"start","generation":0,"utterance_id":"first","duration_ms":1500,
              "speech_boundaries":[timing]})
    snapshot=p.snapshot()
    assert snapshot["speech_boundaries"]==[timing]
    snapshot["speech_boundaries"][0]["char_index"]=999
    assert p.snapshot()["speech_boundaries"][0]["char_index"]==2
    p.notify({"status":"end","generation":0,"utterance_id":"first"})
    assert p.snapshot()["speech_boundaries"]==[timing]
    p.interrupt(1)
    assert p.snapshot()["speech_boundaries"]==[]
    p.accept(1,"second")
    assert not p.notify({"status":"start","generation":0,"utterance_id":"first",
                         "speech_boundaries":[timing]})
    assert p.snapshot()["speech_boundaries"]==[]


def test_late_media_and_retried_interrupt_do_not_resume_old_speech():
    p = MODULE.Playback()
    p.accept(0, "first")
    p.interrupt(1)
    assert not p.notify({"status": "start", "generation": 0, "utterance_id": "first"})
    p.accept(1, "second")
    assert not p.interrupt(1)
    assert p.snapshot()["status"] == "preparing"
    assert not p.notify({"status": "end", "generation": 1, "utterance_id": "first"})
    assert p.notify({"status": "start", "generation": 1, "utterance_id": "second"})


def test_stale_start_after_end_is_ignored():
    p = MODULE.Playback()
    p.accept(0, "first")
    p.notify({"status": "end", "generation": 0, "utterance_id": "first"})
    assert not p.notify({"status": "start", "generation": 0, "utterance_id": "first"})


@pytest.mark.parametrize("generation", [-1, 0.0, True, "0", 1])
def test_rejects_invalid_or_future_speak_generation(generation):
    with pytest.raises(ValueError):
        MODULE.Playback().accept(generation, "id")


def test_closed_session_cannot_accept_or_report_media():
    p = MODULE.Playback()
    p.closed = True
    with pytest.raises(ValueError):
        p.accept(0, "id")
    assert not p.notify({"status": "start", "generation": 0, "utterance_id": None})


def test_does_not_queue_two_utterances_without_actual_end():
    p = MODULE.Playback()
    p.accept(0, "first")
    with pytest.raises(ValueError):
        p.accept(0, "second")
