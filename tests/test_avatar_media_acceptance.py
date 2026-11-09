"""Quality acceptance rejects starvation even when display FPS looks healthy."""
from fractions import Fraction

import pytest

from local_avatar_runtime.media_metrics import (
    MediaTiming, playback_cadence_checks, model_window_metrics, model_alignment_checks,
)


def sample(period, pts_step, base, *, frames=501, tail=.02):
    clock = MediaTiming()
    for i in range(frames):
        clock.observe(10 + i * period, i * pts_step, base)
    return clock.snapshot(window_started=10, window_ended=10 + (frames - 1) * period + tail)


def healthy():
    return (sample(.02, 960, Fraction(1, 48000)),
            sample(.04, 3600, Fraction(1, 90000)))


def test_continuous_realtime_audio_and_video_pass_local_receive_bounds():
    assert all(playback_cadence_checks(*healthy()).values())


def test_slow_audio_fails_even_when_video_is_25fps():
    _, video = healthy()
    audio = sample(.024, 960, Fraction(1, 48000))
    checks = playback_cadence_checks(audio, video)
    assert checks["video_clock_runs_at_real_time"]
    assert not checks["audio_clock_runs_at_real_time"]
    assert not checks["audio_at_least_47_frames_per_full_second"]


def test_last_packet_stall_cannot_hide_in_good_packet_average():
    _, video = healthy()
    audio = sample(.02, 960, Fraction(1, 48000), tail=1)
    assert audio["mean_received_frame_rate"] == 50
    assert not playback_cadence_checks(audio, video)["audio_at_least_47_frames_per_full_second"]


@pytest.mark.parametrize("track,key,value", [
    (0, "inter_frame_gap_max_seconds", .121),
    (0, "inter_frame_gap_p95_seconds", .051),
    (1, "inter_frame_gap_max_seconds", .151),
    (0, "media_pts_rate_per_wall_second", .949),
    (1, "media_pts_rate_per_wall_second", 1.051),
    (0, "invalid_or_missing_media_pts_frames", 1),
    (1, "media_pts_discontinuities", 1),
    (0, "observation_limit_reached", True),
    (1, "media_pts_clock_comparable", False),
])
def test_gaps_drift_and_invalid_clocks_are_not_accepted(track, key, value):
    data = list(healthy())
    data[track][key] = value
    assert not all(playback_cadence_checks(*data).values())


@pytest.mark.parametrize("bad", [None, {}, {"media_pts_rate_per_wall_second": float("nan")}])
def test_missing_metrics_fail_closed(bad):
    assert not all(playback_cadence_checks(bad, bad).values())


def model_data(frames=0, repeats=0, age=40):
    return {"rendered_model_frames": frames, "model_render_seconds": frames / 30,
            "delivered_fresh_model_frames": frames, "repeated_model_video_frames": repeats,
            "discarded_late_model_frames": 0, "skipped_model_video_frames": 0,
            "audio_clock_skipped_slots": 0, "video_clock_skipped_slots": 0,
            "max_video_source_age_ms": age, "max_audio_video_source_delta_ms": age + 20,
            "renderer_stalled": False,"video_delivery_stalled":False}


def test_repeated_rtp_frames_cannot_pass_as_25_fresh_model_fps():
    result = model_window_metrics(model_data(), model_data(frames=100, repeats=150), 10)
    assert result["model_compute_frames_per_second"] == 30
    assert result["fresh_model_delivery_frames_per_second"] == 10
    assert result["repeated_model_video_frames"] == 150
    assert not model_alignment_checks(result)["target_fresh_model_delivery_with_one_boundary_frame_allowance"]


def test_good_fresh_model_delivery_and_source_indices_pass():
    result = model_window_metrics(model_data(), model_data(frames=250), 10)
    assert all(model_alignment_checks(result).values())


@pytest.mark.parametrize("before,after,elapsed", [(None, None, 10), ({}, {}, 10),
    (model_data(100), model_data(0), 10), (model_data(), model_data(250), 0),
    (model_data(), model_data(250), float("nan")),
])
def test_absent_or_reset_model_diagnostics_fail_closed(before, after, elapsed):
    assert not all(model_alignment_checks(model_window_metrics(before, after, elapsed)).values())


def test_old_lip_source_is_not_accepted_just_because_audio_is_continuous():
    result = model_window_metrics(model_data(), model_data(frames=250, age=240), 10)
    assert not model_alignment_checks(result)["max_video_source_age_at_most_120ms"]
    assert not model_alignment_checks(result)["max_audio_video_source_delta_at_most_160ms"]


def test_20hz_sampling_accepts_one_endpoint_frame_not_slow_generation():
    checks_key = "target_fresh_model_delivery_with_one_boundary_frame_allowance"
    assert model_alignment_checks(model_window_metrics(model_data(), model_data(199), 10.016))[checks_key]
    assert not model_alignment_checks(model_window_metrics(model_data(), model_data(198), 10.016))[checks_key]


def test_declared_18fps_is_measured_without_claiming_20fps():
    after = {**model_data(180), 'target_model_frame_rate': 18}
    result = model_window_metrics(model_data(), after, 10)
    assert result['target_model_frame_rate'] == 18
    assert result['fresh_model_delivery_frames_per_second'] == 18
    assert all(model_alignment_checks(result).values())
    after['delivered_fresh_model_frames'] = 178
    assert not all(model_alignment_checks(model_window_metrics(model_data(), after, 10)).values())
