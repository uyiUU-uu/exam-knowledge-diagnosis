"""Idle PCM keepalive boundaries with fake frames; no AV, Torch or worker calls."""
import pytest

from local_avatar_runtime.control import Playback
from local_avatar_runtime.idle_audio import silence_when_idle


class Plane:
    def __init__(self):
        self.updates = []
        self.content = None

    def update(self, content):
        self.updates.append(content)
        self.content = content


class Frame:
    def __init__(self, **kwargs):
        self.arguments = kwargs
        self.planes = [Plane()]
        self.sample_rate = None


class Factory:
    def __init__(self):
        self.frames = []

    def __call__(self, **kwargs):
        frame = Frame(**kwargs)
        self.frames.append(frame)
        return frame


def unchanged_state(playback):
    return {name: getattr(playback, name) for name in
            ("generation", "utterance_id", "status", "duration_ms", "event_seq", "closed", "created", "touched")}


@pytest.mark.parametrize("status", ["idle", "interrupted", "preparing"])
def test_allowed_idle_states_create_exact_zero_mono_16khz_pcm_without_events(status):
    playback, factory = Playback(), Factory()
    playback.generation = 8
    playback.status = status
    playback.utterance_id = "current-utterance" if status == "preparing" else None
    playback.duration_ms, playback.event_seq = 900, 13
    before = unchanged_state(playback)
    frame, event = silence_when_idle(playback, "audio", factory)
    assert frame.arguments == {"format": "s16", "layout": "mono", "samples": 320}
    assert frame.sample_rate == 16000 and frame.planes[0].updates == [bytes(640)]
    assert len(frame.planes[0].content) == 320 * 2 and set(frame.planes[0].content) == {0}
    assert event == {"generation": 8, "_silence_filler": True}
    assert "utterance_id" not in event and "status" not in event and "duration_ms" not in event
    assert unchanged_state(playback) == before
    # Even a mistaken caller must not turn these event-free zeros into a start,
    # finish or failure transition. The server explicitly skips notify as well.
    assert playback.notify(event) is False
    assert unchanged_state(playback) == before


@pytest.mark.parametrize("status", ["speaking", "ended", "error", "unknown"])
def test_non_idle_states_never_fabricate_audio_frames(status):
    playback, factory = Playback(), Factory()
    playback.status = status
    before = unchanged_state(playback)
    assert silence_when_idle(playback, "audio", factory) is None
    assert factory.frames == [] and unchanged_state(playback) == before


@pytest.mark.parametrize("status", ["idle", "interrupted", "preparing", "speaking", "ended", "error"])
def test_closed_playback_never_emits_pcm_in_any_state(status):
    playback, factory = Playback(), Factory()
    playback.closed, playback.status = True, status
    before = unchanged_state(playback)
    assert silence_when_idle(playback, "audio", factory) is None
    assert factory.frames == [] and unchanged_state(playback) == before


@pytest.mark.parametrize("kind", ["video", "", None, "AUDIO", "unknown"])
def test_video_and_other_track_kinds_never_get_synthetic_frames(kind):
    playback, factory = Playback(), Factory()
    before = unchanged_state(playback)
    assert silence_when_idle(playback, kind, factory) is None
    assert factory.frames == [] and unchanged_state(playback) == before


def test_every_filler_is_fresh_and_uses_current_generation_without_old_utterance():
    playback, factory = Playback(), Factory()
    first, first_event = silence_when_idle(playback, "audio", factory)
    assert playback.interrupt(1) is True
    second, second_event = silence_when_idle(playback, "audio", factory)
    playback.accept(1, "new-utterance")
    before = unchanged_state(playback)
    third, third_event = silence_when_idle(playback, "audio", factory)
    assert len(factory.frames) == 3 and len({id(frame) for frame in factory.frames}) == 3
    assert first.planes[0] is not second.planes[0] and second.planes[0] is not third.planes[0]
    assert first_event == {"generation": 0, "_silence_filler": True}
    assert second_event == third_event == {"generation": 1, "_silence_filler": True}
    assert "utterance_id" not in third_event and unchanged_state(playback) == before
    # A consumer's mutable frame/metadata cannot corrupt the next keepalive.
    first.planes[0].update(b"modified-old-frame")
    first_event["generation"] = -1
    assert second.planes[0].content == third.planes[0].content == bytes(640)
    assert second_event["generation"] == third_event["generation"] == 1


def test_factory_runs_inside_playback_lock_and_does_not_modify_timing_or_status():
    class Guard:
        def __init__(self):
            self.active = False
            self.entries = 0

        def __enter__(self):
            self.active = True
            self.entries += 1

        def __exit__(self, *args):
            self.active = False

    playback = Playback()
    playback.lock = Guard()
    before = unchanged_state(playback)
    def factory(**kwargs):
        assert playback.lock.active is True
        return Frame(**kwargs)
    frame, event = silence_when_idle(playback, "audio", factory)
    assert playback.lock.entries == 1 and playback.lock.active is False
    assert frame.planes[0].content == bytes(640) and event["_silence_filler"] is True
    assert unchanged_state(playback) == before
