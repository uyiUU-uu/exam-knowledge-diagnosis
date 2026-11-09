"""Pure fake receive clocks: no AV, torch, GPU, network or captured media."""
import json
from fractions import Fraction

import pytest

from local_avatar_runtime.media_metrics import MAX_FRAMES, MediaTiming


def test_empty_and_single_frame_have_no_invented_rate_or_elapsed():
    timing = MediaTiming()
    empty = timing.snapshot()
    assert empty["frame_count"] == 0
    assert empty["mean_received_frame_rate"] is None
    assert empty["media_pts_elapsed_seconds"] is None
    assert empty["inter_frame_gap_max_seconds"] is None
    timing.observe(10, 0, Fraction(1, 90000))
    single = timing.snapshot()
    assert single["frame_count"] == 1
    assert single["mean_received_frame_rate"] is None
    assert single["media_pts_clock_comparable"] is False
    json.dumps(single, allow_nan=False)


@pytest.mark.parametrize("period,pts_step,base,fps", [
    (.04, 3600, Fraction(1, 90000), 25),
    (.02, 960, Fraction(1, 48000), 50),
])
def test_regular_video_and_audio_clocks(period, pts_step, base, fps):
    timing = MediaTiming()
    for i in range(4):
        assert timing.observe(10 + i * period, i * pts_step, base)
    result = timing.snapshot()
    assert result["frame_count"] == 4
    assert result["mean_received_frame_rate"] == fps
    assert result["inter_frame_gap_max_seconds"] == period
    assert result["inter_frame_gap_p95_seconds"] == period
    assert result["media_pts_minus_receive_elapsed_seconds"] == 0
    assert result["media_pts_rate_per_wall_second"] == 1


def test_slow_delivery_is_diagnostic_not_a_quality_pass():
    timing = MediaTiming()
    for i in range(101):
        timing.observe(20 + i * .06, i * 3600, Fraction(1, 90000))
    result = timing.snapshot()
    assert result["mean_received_frame_rate"] == 16.666667
    assert result["media_pts_elapsed_seconds"] == 4
    assert result["media_pts_receive_elapsed_seconds"] == 6
    assert result["media_pts_minus_receive_elapsed_seconds"] == -2
    assert result["media_pts_rate_per_wall_second"] == .666667
    assert "passed" not in result
    assert "lip_sync" not in result


def test_fixed_audio_window_includes_end_gap_in_rate():
    timing = MediaTiming()
    # The caller creates this collector at first sound, not during preparation.
    for i in range(5):
        timing.observe(12 + i * .02, 320 * i, Fraction(1, 16000))
    result = timing.snapshot(window_started=12, window_ended=12.2)
    assert result["frame_count"] == 5
    assert result["received_span_seconds"] == .08
    assert result["mean_received_frame_rate"] == 50
    assert result["window_duration_seconds"] == .2
    assert result["frames_per_window_second"] == 25


def test_gap_storage_is_bounded_but_max_includes_older_gaps():
    timing = MediaTiming(gap_samples=3)
    for clock in (0, 10, 11, 12, 13):
        timing.observe(clock)
    result = timing.snapshot()
    assert result["gap_samples_retained"] == 3
    assert result["gap_samples_are_rolling"] is True
    assert result["inter_frame_gap_max_seconds"] == 10
    assert result["inter_frame_gap_p95_seconds"] == 1
    # No raw gap arrays or received timestamps are returned to JSON reports.
    assert all(value is None or type(value) in (int, float, bool) for value in result.values())


def test_gap_p95_uses_documented_floor_rank():
    timing = MediaTiming()
    clock = 0
    timing.observe(clock)
    for gap in range(1, 21):
        clock += gap
        timing.observe(clock)
    result = timing.snapshot()
    assert result["inter_frame_gap_p95_seconds"] == 19
    assert result["inter_frame_gap_max_seconds"] == 20


@pytest.mark.parametrize("bad", [None, True, "1", float("nan"), float("inf"),
                                     -1, 10**400, 1e13])
def test_invalid_receive_values_are_rejected_without_nonfinite_output(bad):
    timing = MediaTiming()
    assert timing.observe(bad) is False
    result = timing.snapshot()
    assert result["frame_count"] == 0
    assert result["invalid_receive_clock_frames"] == 1
    json.dumps(result, allow_nan=False)


def test_backwards_receive_clock_is_rejected_duplicate_clock_safe():
    timing = MediaTiming()
    timing.observe(10)
    assert timing.observe(9) is False
    assert timing.observe(10) is True
    result = timing.snapshot()
    assert result["frame_count"] == 2
    assert result["invalid_receive_clock_frames"] == 1
    assert result["inter_frame_gap_max_seconds"] == 0
    assert result["mean_received_frame_rate"] is None


@pytest.mark.parametrize("pts,base", [
    (None, None), (True, Fraction(1, 16000)), (float("nan"), .02),
    (float("inf"), .02), (10**400, .02), (2**54, .02),
    (320, 0), (320, -.02), (320, float("nan")), (320, 2), (320, "0.02"),
])
def test_missing_invalid_huge_pts_never_prevents_receive_gap_metrics(pts, base):
    timing = MediaTiming()
    timing.observe(10, pts, base)
    timing.observe(10.02, pts, base)
    result = timing.snapshot()
    assert result["frame_count"] == 2
    assert result["invalid_or_missing_media_pts_frames"] == 2
    assert result["inter_frame_gap_max_seconds"] == .02
    assert result["media_pts_clock_comparable"] is False
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("last_pts", [-1, 1_000_001])
def test_pts_reset_or_large_jump_invalidates_whole_window_drift(last_pts):
    timing = MediaTiming()
    timing.observe(10, 0, Fraction(1, 16000))
    timing.observe(10.02, 320, Fraction(1, 16000))
    timing.observe(10.04, last_pts, Fraction(1, 16000))
    result = timing.snapshot()
    assert result["media_pts_discontinuities"] == 1
    assert result["media_pts_clock_comparable"] is False
    assert result["media_pts_elapsed_seconds"] is None
    assert result["media_pts_minus_receive_elapsed_seconds"] is None
    assert result["media_pts_rate_per_wall_second"] is None
    assert result["inter_frame_gap_max_seconds"] == .02


def test_partial_missing_pts_uses_only_valid_paired_clock_endpoints():
    timing = MediaTiming()
    timing.observe(10)
    timing.observe(10.02, 0, Fraction(1, 16000))
    timing.observe(10.04)
    timing.observe(10.06, 640, Fraction(1, 16000))
    result = timing.snapshot()
    assert result["valid_media_pts_frames"] == 2
    assert result["invalid_or_missing_media_pts_frames"] == 2
    assert result["media_pts_clock_comparable"] is True
    assert result["received_span_seconds"] == .06
    assert result["media_pts_receive_elapsed_seconds"] == .04
    assert result["media_pts_elapsed_seconds"] == .04


@pytest.mark.parametrize("limits", [{"gap_samples": 0}, {"gap_samples": 4097},
                                    {"gap_samples": True}, {"gap_samples": 10**400},
                                    {"frame_limit": 0}, {"frame_limit": MAX_FRAMES + 1},
                                    {"frame_limit": True}, {"frame_limit": 10**400}])
def test_unbounded_or_invalid_limits_are_refused(limits):
    with pytest.raises(ValueError):
        MediaTiming(**limits)


def test_frame_count_cap_prevents_unbounded_history():
    timing = MediaTiming(frame_limit=2)
    timing.observe(10)
    timing.observe(11)
    assert timing.observe(12) is False
    assert timing.observe(10**400) is False
    result = timing.snapshot()
    assert result["frame_count"] == 2
    assert result["gap_samples_retained"] == 1
    assert result["observation_limit_reached"] is True


@pytest.mark.parametrize("started,ended", [(None, None), (0, 0), (12, 11),
                                            (float("nan"), 12), (10, float("inf")),
                                            (10.01, 12), (9, 9.5), (True, 12)])
def test_invalid_windows_do_not_fabricate_audio_rate(started, ended):
    timing = MediaTiming()
    timing.observe(10)
    timing.observe(11)
    result = timing.snapshot(window_started=started, window_ended=ended)
    assert result["window_duration_seconds"] is None
    assert result["frames_per_window_second"] is None
    assert result["frame_count"] == 2


def test_empty_window_does_not_claim_frames_or_rate():
    result = MediaTiming().snapshot(window_started=10, window_ended=11)
    assert result["frame_count"] == 0
    assert result["frames_per_window_second"] is None
