"""No GPU, COM, AV, user data or real clock needed for source alignment tests."""
import json
import threading
from fractions import Fraction

import pytest

from local_avatar_runtime.control import Playback
from local_avatar_runtime.realtime_media import (
    AUDIO_SAMPLES, MAX_AUDIO_SAMPLES, RealtimeClock, SynchronizedMedia,
    feature_indices, feature_windows, model_source_indices,
)


META = {"generation": 0, "utterance_id": "fake_utterance"}


def prepared(*, chunks=100, startup=2, buffer=8, max_age=6):
    playback = Playback()
    playback.accept(0, META["utterance_id"])
    media = SynchronizedMedia(playback, startup_frames=startup,
                              max_video_frames=buffer, max_age_frames=max_age)
    # Exact source sample values make accidental shifting/truncation visible.
    audio = range(chunks * AUDIO_SAMPLES)
    assert media.prepare(audio, META)
    return playback, media


def emitted(playback, media, tick):
    samples, event = media.audio(tick)
    if event:
        playback.notify(event)
    return samples, event


def test_shared_rtp_origin_and_track_units():
    now = [10.0]
    clock = RealtimeClock(lambda: now[0])
    assert clock.reserve("audio") == (0, 0, 0, Fraction(1, 16000))
    assert clock.reserve("video") == (0, 0, 0, Fraction(1, 90000))
    assert clock.reserve("audio") == (1, pytest.approx(.02), 320, Fraction(1, 16000))
    assert clock.reserve("video") == (1, pytest.approx(.04), 3600, Fraction(1, 90000))
    now[0] = 10.04
    tick, delay, pts, _ = clock.reserve("audio")
    assert (tick, pts) == (2, 640)
    assert delay == pytest.approx(0, abs=1e-8)


def test_clock_stall_skips_old_slots_instead_of_catch_up_burst():
    now = [1.0]
    clock = RealtimeClock(lambda: now[0])
    clock.reserve("audio")
    clock.reserve("video")
    now[0] = 1.41
    audio = clock.reserve("audio")
    video = clock.reserve("video")
    assert audio[0] == 20 and video[0] == 10
    # Next packet is paced in the future, never a string of immediate old PCM.
    assert clock.reserve("audio")[1] == pytest.approx(.01)
    assert clock.snapshot() == {"audio_clock_skipped_slots": 19, "video_clock_skipped_slots": 9}


@pytest.mark.parametrize("kind", ["", "other", None])
def test_invalid_track_kind(kind):
    with pytest.raises(ValueError):
        RealtimeClock(lambda: 1).reserve(kind)


def test_nonfinite_clock_rejected():
    with pytest.raises(ValueError):
        RealtimeClock(lambda: float("nan")).reserve("audio")


def test_prebuffer_requires_real_model_frames_before_actual_start_event():
    playback, media = prepared()
    assert emitted(playback, media, 0) == (None, None)
    assert media.publish(0, "mouth0", META)
    assert emitted(playback, media, 1) == (None, None)
    assert playback.status == "preparing"
    assert media.publish(1, "mouth1", META)
    samples, event = emitted(playback, media, 4)
    assert list(samples) == list(range(320))
    assert event["status"] == "start"
    assert playback.status == "speaking"
    assert media.video(2) == "mouth0"
    assert media.video(3) == "mouth1"


def test_odd_audio_tick_starts_at_same_future_40ms_video_boundary():
    playback, media = prepared()
    media.publish(0, "frame0", META)
    media.publish(1, "frame1", META)
    assert emitted(playback, media, 5) == (None, None)
    assert media.video(2) is None
    assert emitted(playback, media, 6)[0][0] == 0
    assert media.video(3) == "frame0"
    assert emitted(playback, media, 7)[0][0] == 320
    assert media.video(4) == "frame1"


def test_audio_keeps_original_samples_without_waiting_for_each_rendered_frame():
    playback, media = prepared(startup=2)
    media.publish(0, "frame0", META)
    media.publish(1, "frame1", META)
    for tick in range(8):
        samples, event = emitted(playback, media, tick)
        assert samples[0] == tick * AUDIO_SAMPLES
        assert len(samples) == AUDIO_SAMPLES
        assert event["generation"] == 0
    assert playback.status == "speaking"
    # There was no new model output in that interval; cadence and fresh video
    # are separate quantities, never misreported as real rendered model FPS.
    assert media.snapshot()["rendered_model_frames"] == 2
    assert media.snapshot()["audio_speech_frames_sent"] == 8


def test_short_utterance_can_start_after_renderer_completed_without_16_frames():
    playback, media = prepared(chunks=2, startup=8, buffer=8)
    media.publish(0, "frame", META)
    media.finish_render(META)
    assert emitted(playback, media, 0)[1]["status"] == "start"
    assert emitted(playback, media, 1)[1]["status"] == "end"
    assert playback.status == "ended"
    assert emitted(playback, media, 2) == (None, None)
    assert media.snapshot()["active_pcm_samples"] == 0


def test_clock_skipped_final_packet_is_error_not_fabricated_heard_end():
    playback, media = prepared(chunks=4)
    media.publish(0, "frame0", META)
    media.publish(1, "frame1", META)
    emitted(playback, media, 0)
    assert emitted(playback, media, 10) == (None, None)
    assert playback.status == "error"


def test_video_never_runs_ahead_of_corresponding_pcm_sample_index():
    playback, media = prepared(buffer=8)
    for index in range(8):
        media.publish(index, f"frame{index}", META)
    emitted(playback, media, 20)
    assert media.video(9) is None
    assert media.video(10) == "frame0"
    assert media.video(11) == "frame1"
    assert media.video(13) == "frame3"
    assert media.snapshot()["skipped_model_video_frames"] == 1
    assert media.snapshot()["max_video_source_age_ms"] == 0


def test_hold_frame_is_counted_and_age_bounded_not_called_new_model_output():
    playback, media = prepared(startup=1, max_age=2)
    media.publish(0, "frame0", META)
    emitted(playback, media, 0)
    assert media.video(0) == "frame0"
    assert media.video(1) == "frame0"
    assert media.video(2) == "frame0"
    assert media.video(3) is None
    stats = media.snapshot()
    assert stats["delivered_fresh_model_frames"] == 1
    assert stats["repeated_model_video_frames"] == 3
    assert stats["max_video_source_age_ms"] == 120


def test_renderer_stall_stops_speech_instead_of_freezing_old_mouth_forever():
    playback, media = prepared(startup=1, max_age=2)
    media.publish(0, "frame", META)
    for tick in range(6):
        assert emitted(playback, media, tick)[0] is not None
        if tick == 0:
            assert media.video(0) == "frame"
    assert emitted(playback, media, 6) == (None, None)
    assert playback.status == "error"
    assert media.snapshot()["renderer_stalled"] is True
    assert media.video(3) is None
    assert media.snapshot()["buffered_model_frames"] == 0


def test_video_sender_stall_stops_audio_even_when_gpu_render_buffer_is_full():
    playback, media = prepared(startup=1, buffer=12, max_age=2)
    for source in range(12):
        media.publish(source, f"fresh-render-{source}", META)
    emitted(playback, media, 0)
    assert media.video(0) == "fresh-render-0"
    # GPU is ahead, but no video recv delivers any newer frame. Background
    # inference is not evidence that the student has received a moving mouth.
    for tick in range(1, 6):
        assert emitted(playback, media, tick)[0] is not None
    assert emitted(playback, media, 6) == (None, None)
    stats = media.snapshot()
    assert stats["renderer_stalled"] is False
    assert stats["video_delivery_stalled"] is True
    assert playback.status == "error"
    assert stats["active_pcm_samples"] == 0
    assert stats["buffered_model_frames"] == 0
    assert media.video(3) is None


def test_no_first_video_delivery_has_same_bounded_guard_not_infinite_audio():
    playback, media = prepared(startup=1, buffer=12, max_age=2)
    for source in range(12):
        media.publish(source, f"render-only-{source}", META)
    for tick in range(4):
        assert emitted(playback, media, tick)[0] is not None
    assert emitted(playback, media, 4) == (None, None)
    assert playback.status == "error"
    assert media.snapshot()["video_delivery_stalled"] is True
    assert media.snapshot()["renderer_stalled"] is False


def test_video_sender_resuming_before_guard_retains_original_audio_samples():
    playback, media = prepared(startup=1, buffer=12, max_age=2)
    for source in range(12):
        media.publish(source, f"render-{source}", META)
    for tick in range(16):
        samples, _ = emitted(playback, media, tick)
        assert samples[0] == tick * 320
        # A one-frame delivery pause is acceptable and does not stretch audio.
        if tick % 4 == 0:
            assert media.video(tick // 2) == f"render-{tick // 2}"
    assert playback.status == "speaking"
    assert media.snapshot()["video_delivery_stalled"] is False


def test_interruption_discards_both_pcm_and_video_without_relabelling_old_frames():
    playback, media = prepared()
    media.publish(0, "old0", META)
    media.publish(1, "old1", META)
    emitted(playback, media, 0)
    playback.interrupt(1)
    media.cancel()
    assert emitted(playback, media, 1) == (None, None)
    assert media.video(1) is None
    assert media.publish(2, "late-old-gpu-result", META) is False
    assert media.prepare(range(640), META) is False
    fresh = {"generation": 1, "utterance_id": "new_utterance"}
    playback.accept(1, fresh["utterance_id"])
    assert media.prepare(range(640), fresh)
    media.publish(0, "fresh0", fresh)
    media.finish_render(fresh)
    samples, event = emitted(playback, media, 4)
    assert event["generation"] == 1 and event["utterance_id"] == fresh["utterance_id"]
    assert media.video(2) == "fresh0"


def test_same_generation_new_utterance_fences_previous_output_and_metrics():
    playback, media = prepared(chunks=2)
    media.publish(0, "old", META)
    media.finish_render(META)
    emitted(playback, media, 0)
    emitted(playback, media, 1)
    fresh = {"generation": 0, "utterance_id": "next_utterance"}
    playback.accept(0, fresh["utterance_id"])
    assert media.prepare(range(1280), fresh)
    assert media.publish(1, "old-id", META) is False
    media.add_feature_time(100, META)
    assert media.snapshot()["whisper_feature_seconds"] == 0
    assert media.snapshot()["rendered_model_frames"] == 0


def test_blocked_video_publisher_released_on_cancel():
    playback, media = prepared(startup=1, buffer=1)
    media.publish(0, "frame", META)
    started = threading.Event()
    result = []
    def publish():
        started.set()
        result.append(media.publish(1, "late", META))
    worker = threading.Thread(target=publish)
    worker.start()
    assert started.wait(1)
    playback.interrupt(1)
    media.cancel()
    worker.join(1)
    assert not worker.is_alive()
    assert result == [False]
    assert media.snapshot()["buffered_model_frames"] == 0


def test_buffer_never_exceeds_configured_limit_and_frees_on_delivery():
    playback, media = prepared(buffer=2)
    media.publish(0, "frame0", META)
    media.publish(1, "frame1", META)
    emitted(playback, media, 0)
    assert media.video(0) == "frame0"
    assert media.publish(2, "frame2", META)
    assert media.snapshot()["max_buffered_model_frames"] == 2


@pytest.mark.parametrize("length", [0, 1, 319, 321, MAX_AUDIO_SAMPLES + 320])
def test_invalid_or_excessive_pcm_duration_rejected(length):
    _, media = prepared()
    with pytest.raises(ValueError):
        media.prepare(range(length), META)


@pytest.mark.parametrize("startup,buffer,age", [(0, 8, 6), (9, 8, 6), (1, 129, 6),
                                               (1, 8, 0), (1, 8, 26), (True, 8, 6)])
def test_buffer_bounds_validated(startup, buffer, age):
    with pytest.raises(ValueError):
        SynchronizedMedia(Playback(), startup_frames=startup, max_video_frames=buffer, max_age_frames=age)


def test_numeric_diagnostics_are_bounded_json_without_text_or_pixels():
    playback, media = prepared()
    media.publish(0, object(), META)
    media.add_feature_time(.1, META)
    media.add_render_time(.2, META)
    stats = media.snapshot()
    assert stats["whisper_feature_passes"] == 1
    assert stats["model_render_seconds"] == .2
    assert all(type(value) in (bool, int, float) for value in stats.values())
    encoded = json.dumps(stats, allow_nan=False)
    assert "utterance" not in encoded and "frame0" not in encoded


def test_long_waveform_features_are_one_pass_per_overlapping_28s_block():
    ranges = feature_windows(60 * 16000)
    assert ranges == [(0, 448000, 0, 464000),
                      (448000, 896000, 432000, 912000),
                      (896000, 960000, 880000, 960000)]
    assert all(context_end - context_begin <= 30 * 16000
               for _, _, context_begin, context_end in ranges)
    assert feature_windows(320) == [(0, 320, 0, 320)]


@pytest.mark.parametrize("length", [0, True, MAX_AUDIO_SAMPLES + 1])
def test_features_reject_invalid_or_unbounded_waveform(length):
    with pytest.raises(ValueError):
        feature_windows(length)


def test_whisper_window_uses_exact_global_source_samples_after_context_shift():
    # Frame 700 is 28 s into the full utterance, while its second context starts
    # at 27 s; Whisper 50 Hz frame 50 must be the same original PCM position.
    assert feature_indices(700, 27 * 16000, 1500) == list(range(46, 56))
    assert feature_indices(0, 0, 1500) == [0, 0, 0, 0, 0, 1, 2, 3, 4, 5]
    assert feature_indices(749, 0, 1500)[-1] == 1499


@pytest.mark.parametrize("frame,begin,length", [(-1, 0, 1500), (0, 1, 1500),
                                               (0, 0, 0), (0, 0, 1501)])
def test_invalid_whisper_geometry_rejected(frame, begin, length):
    with pytest.raises(ValueError):
        feature_indices(frame, begin, length)


def test_twenty_model_frames_sample_original_pcm_timestamps_without_slowing_audio():
    selected = model_source_indices(16000, model_fps=20)
    assert selected == [0, 1, 2, 3, 5, 6, 7, 8, 10, 11, 12, 13,
                        15, 16, 17, 18, 20, 21, 22, 23]
    assert len(selected) == 20
    assert len(set(selected)) == 20
    assert all(later > earlier for earlier, later in zip(selected, selected[1:]))
    assert max(selected[index + 1] - selected[index] for index in range(19)) == 2
    # A 1-second input still yields 50 original PCM packets; no time stretch.
    playback, media = prepared(chunks=50, startup=2, buffer=25)
    for source in selected:
        media.publish(source, source, META)
    delivered = []
    for tick in range(50):
        samples, event = emitted(playback, media, tick)
        assert samples[0] == tick * 320
        if tick % 2 == 0:
            delivered.append(media.video(tick // 2))
    assert playback.status == "ended"
    assert delivered == [max(frame for frame in selected if frame <= wanted) for wanted in range(25)]
    assert media.snapshot()["delivered_fresh_model_frames"] == 20
    assert media.snapshot()["repeated_model_video_frames"] == 5
    assert media.snapshot()["max_video_source_age_ms"] == 40


def test_model_source_indices_are_bounded_and_cover_long_waveform_end():
    selected = model_source_indices(180 * 16000, model_fps=20)
    assert len(selected) == 3600
    assert selected[0] == 0 and selected[-1] == 4498
    assert model_source_indices(320) == [0]
    assert model_source_indices(640) == [0]
    assert model_source_indices(960) == [0, 1]


def test_default_model_budget_keeps_audio_duration_and_has_render_headroom():
    selected = model_source_indices(16000)
    assert len(selected) == 18 and len(set(selected)) == 18
    assert selected[0] == 0 and selected[-1] <= 24
    assert all(b > a for a, b in zip(selected, selected[1:]))


@pytest.mark.parametrize("samples,fps", [(0, 20), (MAX_AUDIO_SAMPLES + 1, 20),
                                          (16000, 0), (16000, 26), (16000, True)])
def test_invalid_model_source_sampling_rejected(samples, fps):
    with pytest.raises(ValueError):
        model_source_indices(samples, model_fps=fps)
