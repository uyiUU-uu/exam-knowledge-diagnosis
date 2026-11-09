"""Exercise the real nested LocalPlayer with synthetic PCM and CPU stubs.

Importing server.main would load CUDA/COM/WebRTC, so only its drain function and
LocalPlayer class are compiled. Queue, playback, slot and media code stay real.
"""
import ast
import queue
import threading
import time
import weakref
from bisect import bisect_left
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from local_avatar_runtime.control import Playback
from local_avatar_runtime.motion_library import motion_frame_index, plan_motion
from local_avatar_runtime.prepared_speech import PreparedSpeechSlot
from local_avatar_runtime.realtime_media import (
    AUDIO_SAMPLES, VIDEO_SAMPLES, RealtimeClock, SynchronizedMedia,
    feature_indices, feature_windows,
)


SERVER = Path(__file__).resolve().parents[1] / "local_avatar_runtime/server.py"
INSTANCE_FIELDS = ("frame_list_cycle", "mask_list_cycle", "coord_list_cycle",
                   "mask_coords_list_cycle", "input_latent_list_cycle")


def wait_for(predicate, timeout=2):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            pytest.fail("Synthetic render worker did not reach the expected state")
        threading.Event().wait(.005)


class Speech:
    def __init__(self):
        self.calls, self.pcm_refs = [], []
        self.blocked, self.errors = {}, set()

    def synthesize(self, text, cache, current, *, with_boundaries):
        assert with_boundaries and current()
        self.calls.append((text, threading.get_ident()))
        gate = self.blocked.get(text)
        while gate is not None and not gate.wait(.005):
            if not current():
                raise InterruptedError("Synthetic speech cancelled")
        if not current():
            raise InterruptedError("Synthetic speech cancelled")
        if text in self.errors:
            raise RuntimeError("Synthetic optional prefetch failure")
        pcm = np.full(320, .25, dtype=np.float32)
        self.pcm_refs.append(weakref.ref(pcm))
        return pcm, [{"name": "sentence-end", "char_index": len(text),
                      "length": 0, "audio_offset_ms": 20}]


class Track:
    def __init__(self, player, kind):
        self.kind, self.stops = kind, 0

    def stop(self):
        self.stops += 1


def cache_parts(value):
    return ([np.full((2, 2, 3), value, dtype=np.uint8) for _ in range(2)],
            [object(), object()], [[0, 0, 2, 2]] * 2, [[0, 0, 2, 2]] * 2,
            [object(), object()], [])


@pytest.fixture
def make_player(tmp_path):
    players = []

    def make(speech=None, *, library=None, loader=None):
        speech = speech or Speech()
        primary = cache_parts(0)
        namespace = {
            "queue": queue, "threading": threading, "time": time, "np": np,
            "torch": SimpleNamespace(inference_mode=lambda: lambda function: function),
            "RealtimeClock": RealtimeClock, "SynchronizedMedia": SynchronizedMedia,
            "PreparedSpeechSlot": PreparedSpeechSlot, "LocalTrack": Track,
            "plan_motion": plan_motion, "motion_frame_index": motion_frame_index,
            "motion_library": library or {}, "load_motion_cache": loader,
            "avatar": primary[:5], "alpha_frames": primary[5], "loop_start": 0,
            "personal_voice": speech, "root": tmp_path,
            "AUDIO_SAMPLES": AUDIO_SAMPLES, "VIDEO_SAMPLES": VIDEO_SAMPLES,
            "RENDER_BATCH_SIZE": 8, "feature_windows": feature_windows,
            "feature_indices": feature_indices, "bisect_left": bisect_left,
            # This test checks producer ordering and state, not model FPS.
            "model_source_indices": lambda length: [0],
        }
        tree = ast.parse(SERVER.read_text(encoding="utf-8"))
        main = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "main")
        nodes = [node for node in main.body if isinstance(node, (ast.FunctionDef, ast.ClassDef))
                 and node.name in {"drain", "LocalPlayer"}]
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SERVER), "exec"), namespace)
        player_type = namespace["LocalPlayer"]
        player_type.watermark = staticmethod(lambda frame: None)
        render_threads = []

        def infer_sources(self, selected, chunks):
            render_threads.append(threading.get_ident())
            return [np.zeros((2, 2, 3), dtype=np.uint8) for _ in selected]
        player_type.infer_sources = infer_sources
        instance = SimpleNamespace(**dict(zip(INSTANCE_FIELDS, primary[:5])),
            audio_processor=SimpleNamespace(audio2feat=lambda audio: np.zeros((1500, 384), dtype=np.float32)),
            paste_back_frame=lambda predicted, index: predicted.copy())
        playback = Playback()
        player = player_type(instance, playback)
        players.append((player, speech))
        return player, playback, speech, namespace["avatar"], render_threads

    yield make
    for player, speech in players:
        for gate in speech.blocked.values():
            gate.set()
        with player.playback.lock:
            player.playback.closed = True
            player.request_stop()
        player.join()


def active_media(player, playback):
    metadata = {"generation": 0, "utterance_id": "active"}
    playback.accept(0, "active")
    playback.notify({**metadata, "status": "start"})
    pcm = np.full(640, -.25, dtype=np.float32)
    player.media.prepare(pcm, metadata)
    player.media.publish(0, "currently-visible-mouth", metadata)
    return pcm, metadata


def finished_identity(playback, name="previous"):
    playback.accept(playback.generation, name)
    playback.notify({"generation": playback.generation, "utterance_id": name, "status": "end"})


def test_preparation_keeps_current_pcm_video_events_and_motion_untouched(make_player):
    player, playback, speech, _, render_threads = make_player()
    pcm, current = active_media(player, playback)
    before = playback.snapshot(), player.media.snapshot(), player.motion_plan.copy()
    assert player.prepare_next("next", {"generation": 0, "utterance_id": "next"}) is False
    wait_for(lambda: player.prepared.snapshot()["state"] == "ready")
    assert player.prepare_next("next", {"generation": 0, "utterance_id": "next"}) is True
    assert player.media.audio_data is pcm and player.media.current(current)
    assert list(player.media.pending) == [(0, "currently-visible-mouth")]
    assert (playback.snapshot(), player.media.snapshot(), player.motion_plan) == before
    assert len(speech.calls) == 1 and not render_threads


def test_matching_pending_preparation_is_reused_after_accept_with_a_gesture(make_player):
    speech = Speech()
    speech.blocked["next"] = threading.Event()
    player, playback, _, _, render_threads = make_player(speech)
    finished_identity(playback)
    metadata = {"generation": 0, "utterance_id": "next"}
    player.prepare_next("next", metadata)
    wait_for(lambda: player.prepared.snapshot()["state"] == "preparing" and len(speech.calls) == 1)
    playback.accept(0, "next")
    player.submit("next", {**metadata, "gesture": "question"})
    assert player.prepared.snapshot()["state"] == "preparing"
    speech.blocked["next"].set()
    wait_for(lambda: player.media.render_finished)
    assert len(speech.calls) == 1
    assert player.prepared.snapshot()["hits"] == 1
    assert player.prepared.snapshot()["state"] == "empty"
    assert player.media.metadata["utterance_id"] == "next"
    assert player.media.metadata["speech_boundaries"][0]["audio_offset_ms"] == 420
    assert set(render_threads) == {speech.calls[0][1]} == {player.worker.ident}


def test_consumed_pcm_is_released_from_worker_locals_after_cache_hit(make_player):
    player, playback, speech, _, _ = make_player()
    finished_identity(playback)
    metadata = {"generation": 0, "utterance_id": "next"}
    player.prepare_next("next", metadata)
    wait_for(lambda: player.prepared.snapshot()["state"] == "ready")
    original = speech.pcm_refs[0]
    playback.accept(0, "next")
    player.submit("next", metadata)
    wait_for(lambda: player.media.render_finished)
    assert player.media.audio_data.size == 320 + 6400 + 3200
    wait_for(lambda: original() is None)


@pytest.mark.parametrize("change", ["text", "utterance", "generation"])
def test_actual_speech_cache_identity_never_reuses_different_material(make_player, change):
    player, playback, speech, _, _ = make_player()
    finished_identity(playback)
    prepared = {"generation": 0, "utterance_id": "next"}
    player.prepare_next("next", prepared)
    wait_for(lambda: player.prepared.snapshot()["state"] == "ready")
    actual, text = dict(prepared), "next"
    if change == "text":
        text = "changed text"
    elif change == "utterance":
        actual["utterance_id"] = "different"
    else:
        playback.interrupt(1)
        player.flush()
        actual["generation"] = 1
    playback.accept(actual["generation"], actual["utterance_id"])
    player.submit(text, actual)
    wait_for(lambda: player.media.render_finished)
    assert len(speech.calls) == 2 and player.prepared.snapshot()["hits"] == 0
    assert player.media.metadata["generation"] == actual["generation"]
    assert player.media.metadata["utterance_id"] == actual["utterance_id"]


def test_optional_prefetch_error_does_not_fail_or_replace_active_media(make_player):
    speech = Speech()
    speech.errors.add("next")
    player, playback, _, _, _ = make_player(speech)
    pcm, metadata = active_media(player, playback)
    before = playback.snapshot(), player.media.snapshot()
    player.prepare_next("next", {"generation": 0, "utterance_id": "next"})
    wait_for(lambda: len(speech.calls) == 1 and player.prepared.snapshot()["state"] == "empty")
    assert player.media.audio_data is pcm and player.media.current(metadata)
    assert (playback.snapshot(), player.media.snapshot()) == before


def test_full_preparation_queue_rolls_back_the_optional_slot_without_failing_playback(make_player):
    speech = Speech()
    speech.blocked["blocked preparation"] = threading.Event()
    player, playback, _, _, _ = make_player(speech)
    pcm, metadata = active_media(player, playback)
    before = playback.snapshot(), player.media.snapshot()
    player.prepare_next("blocked preparation", {"generation": 0, "utterance_id": "blocked"})
    wait_for(lambda: len(speech.calls) == 1 and player.prepared.snapshot()["state"] == "preparing")
    # Cleared tokens may remain queued briefly while an older producer exits.
    # Inject two stale jobs to exercise the bounded queue's failure contract.
    with playback.lock:  # The blocked producer cannot drain jobs mid-assertion.
        player.prepared.clear()
        player.jobs.put_nowait(("prepare", "stale one", {"generation": 0, "utterance_id": "one", "ticket": -1}))
        player.jobs.put_nowait(("prepare", "stale two", {"generation": 0, "utterance_id": "two", "ticket": -2}))
        with pytest.raises(ValueError, match="Next speech queue is occupied"):
            player.prepare_next("fresh optional", {"generation": 0, "utterance_id": "fresh"})
        assert player.prepared.snapshot()["state"] == "empty" and player.jobs.qsize() == 2
    assert player.media.audio_data is pcm and player.media.current(metadata)
    assert (playback.snapshot(), player.media.snapshot()) == before


def test_flush_cancels_active_work_drops_queued_preparation_and_allows_fresh_generation(make_player):
    speech = Speech()
    speech.blocked["active"] = threading.Event()
    player, playback, _, _, _ = make_player(speech)
    playback.accept(0, "active")
    player.submit("active", {"generation": 0, "utterance_id": "active"})
    wait_for(lambda: len(speech.calls) == 1)
    player.prepare_next("next", {"generation": 0, "utterance_id": "next"})
    assert player.jobs.qsize() == 1 and player.prepared.snapshot()["state"] == "queued"
    playback.interrupt(1)
    player.flush()
    assert player.jobs.empty() and player.prepared.snapshot()["state"] == "empty"
    assert player.media.audio_data is None
    playback.accept(1, "fresh")
    player.submit("fresh", {"generation": 1, "utterance_id": "fresh"})
    wait_for(lambda: player.media.render_finished)
    assert [text for text, _ in speech.calls] == ["active", "fresh"]
    assert player.media.metadata["generation"] == 1
    assert playback.status == "preparing"  # No stale error/end was reported.


def test_quit_cancels_inflight_preparation_and_releases_queued_and_pcm_state(make_player):
    speech = Speech()
    speech.blocked["next"] = threading.Event()
    player, playback, _, _, _ = make_player(speech)
    finished_identity(playback)
    player.prepare_next("next", {"generation": 0, "utterance_id": "next"})
    wait_for(lambda: len(speech.calls) == 1 and player.prepared.snapshot()["state"] == "preparing")
    with playback.lock:
        playback.closed = True
        player.request_stop()
    player.join()
    assert not player.worker.is_alive() and player.jobs.empty()
    assert player.prepared.snapshot()["state"] == "empty" and player.media.audio_data is None
    assert player.audio.stops == player.video.stops == 1
    assert playback.status == "ended"


def motion_actions():
    return {"actions": {cue: {"cue": cue, "asset_id": asset, "reviewed": True,
            "frame_count": 2, "frame_start": 0, "frame_end": 1,
            "neutral_start": 0, "neutral_end": 1}
            for cue, asset in [("explain", "one"), ("compare", "one"), ("question", "two")]}}


def test_switching_external_motion_releases_instance_references_before_loading_next_asset(make_player):
    loads, observations = [], []
    state = {}
    def loader(library, asset):
        loads.append(asset)
        if asset == "two":
            player, primary = state["player"], state["primary"]
            observations.append(all(getattr(player.instance, field) is expected
                                    for field, expected in zip(INSTANCE_FIELDS, primary)))
            assert player.external_asset is None and player.render_avatar is primary
        return cache_parts(1 if asset == "one" else 2)
    player, _, _, primary, _ = make_player(library=motion_actions(), loader=loader)
    state.update(player=player, primary=primary)
    player.activate_motion("explain")
    player.activate_motion("compare")
    assert loads == ["one"]  # Reuse exactly this CPU asset, no second decode.
    player.activate_motion("question")
    assert observations == [True] and loads == ["one", "two"]


def test_join_restores_primary_instance_fields_and_drops_external_cache(make_player):
    player, playback, _, primary, _ = make_player(library=motion_actions(), loader=lambda *args: cache_parts(1))
    player.activate_motion("explain")
    with playback.lock:
        playback.closed = True
        player.request_stop()
    player.join()
    assert player.external_asset is None
    assert all(getattr(player.instance, field) is expected for field, expected in zip(INSTANCE_FIELDS, primary))


def test_cancelled_motion_load_does_not_use_cooldown_or_suppress_the_next_real_cue(make_player):
    state, loads = {}, []
    def loader(library, asset):
        loads.append(asset)
        playback, player = state["playback"], state["player"]
        playback.interrupt(1)
        player.flush()
        return cache_parts(1)
    player, playback, _, _, _ = make_player(library=motion_actions(), loader=loader)
    state.update(player=player, playback=playback)
    old = {"generation": 0, "utterance_id": "old"}
    playback.accept(0, "old")
    player.activate_motion("explain", old)
    assert player.last_gesture is None and player.last_gesture_time == -float("inf")
    fresh = {"generation": 1, "utterance_id": "fresh"}
    playback.accept(1, "fresh")
    player.activate_motion("explain", fresh)
    assert player.motion_plan["recorded"] is True and player.last_gesture == "explain"
    assert loads == ["one"]
