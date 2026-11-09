"""No GPU, personal data, I/O or wall-clock waits."""
import pytest

from local_avatar_runtime.control import Playback
from local_avatar_runtime.prepared_speech import PreparedSpeechSlot, MAX_PREPARED_SAMPLES

NEXT = {"generation": 0, "utterance_id": "next"}


def make_slot():
    playback = Playback()
    playback.accept(0, "active")
    playback.notify({"generation": 0, "utterance_id": "active", "status": "start"})
    return playback, PreparedSpeechSlot(playback)


def test_preparation_never_replaces_or_starts_current_playback():
    playback, slot = make_slot()
    before = playback.snapshot()
    added, token = slot.reserve("下一句。", NEXT)
    assert added and slot.begin(token) == "下一句。"
    assert slot.complete(token, [0., .2], [{"name": "sentence-end"}])
    assert playback.snapshot() == before
    assert slot.snapshot()["state"] == "ready"


def test_exact_reuse_is_one_shot_and_contains_real_payload():
    playback, slot = make_slot()
    _, token = slot.reserve("下一句。", NEXT)
    slot.begin(token)
    pcm = [0., .1, -.1]
    slot.complete(token, pcm, [{"name": "sentence-end", "audio_offset_ms": 3 / 16}])
    assert slot.retain_for("下一句。", NEXT)
    assert slot.take("下一句。", NEXT)[0] is pcm
    assert slot.take("下一句。", NEXT) is None
    assert slot.snapshot()["hits"] == 1
    assert playback.status == "speaking"


def test_slot_is_idempotent_and_rejects_a_second_unrelated_preparation():
    _, slot = make_slot()
    added, token = slot.reserve("A", NEXT)
    assert added
    assert slot.reserve("A", NEXT) == (False, token)
    for text, meta in [("B", NEXT), ("A", {**NEXT, "utterance_id": "other"})]:
        with pytest.raises(ValueError):
            slot.reserve(text, meta)


def test_interrupt_and_reused_id_cannot_commit_old_pcm():
    playback, slot = make_slot()
    _, old = slot.reserve("A", NEXT)
    slot.begin(old)
    playback.interrupt(1)
    slot.clear()
    _, new = slot.reserve("A", {**NEXT, "generation": 1})
    slot.begin(new)
    assert not slot.complete(old, [1.], [])
    assert slot.complete(new, [2.], [])
    assert slot.take("A", NEXT) is None
    assert slot.take("A", {**NEXT, "generation": 1})[0] == [2.]


def test_same_generation_clear_also_fences_an_inflight_result():
    _, slot = make_slot()
    _, old = slot.reserve("A", NEXT)
    slot.begin(old)
    slot.clear()
    _, new = slot.reserve("A", NEXT)
    slot.begin(new)
    assert old != new and not slot.complete(old, [1.], [])
    assert slot.complete(new, [2.], [])


def test_unrelated_actual_speech_drops_speculative_material():
    _, slot = make_slot()
    _, token = slot.reserve("A", NEXT)
    slot.begin(token)
    assert not slot.retain_for("B", NEXT)
    assert not slot.current(token)
    assert slot.snapshot()["state"] == "empty"


@pytest.mark.parametrize("meta", [
    {"generation": True, "utterance_id": "next"},
    {"generation": 1, "utterance_id": "next"},
    {"generation": 0, "utterance_id": "../file"},
])
def test_invalid_identity_is_rejected(meta):
    _, slot = make_slot()
    with pytest.raises(ValueError):
        slot.reserve("A", meta)


@pytest.mark.parametrize("text", ["", " ", "a\0b", "a" * 4001])
def test_invalid_text_is_rejected(text):
    _, slot = make_slot()
    with pytest.raises(ValueError):
        slot.reserve(text, NEXT)


def test_memory_and_lifetime_are_bounded():
    playback, _ = make_slot()
    now = [0.]
    slot = PreparedSpeechSlot(playback, now=lambda: now[0])
    _, token = slot.reserve("A", NEXT)
    slot.begin(token)
    assert not slot.complete(token, range(MAX_PREPARED_SAMPLES + 1), [])
    _, token = slot.reserve("A", NEXT)
    now[0] = 90.
    assert not slot.current(token)
    assert slot.snapshot()["pcm_samples"] == 0
    assert set(slot.snapshot()) == {"state", "pcm_samples", "hits", "misses", "discarded"}


def test_closed_session_rejects_preparation_and_old_commit():
    playback, slot = make_slot()
    _, token = slot.reserve("A", NEXT)
    slot.begin(token)
    playback.closed = True
    assert not slot.complete(token, [1.], [])
    with pytest.raises(ValueError):
        slot.reserve("B", NEXT)
