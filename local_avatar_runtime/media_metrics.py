"""Bounded receive-clock diagnostics; no frames, samples or media are retained.

These measurements describe one receiver, not perceptual lip sync or continuous
browser playback. PTS clocks from different tracks are deliberately not compared.
"""
from __future__ import annotations

import math
from collections import deque
from numbers import Real


MAX_GAP_SAMPLES = 4096
MAX_FRAMES = 1_000_000
MAX_CLOCK_SECONDS = 1_000_000_000_000
MAX_EXACT_COUNTER = 2**53 - 1
MAX_MEDIA_STEP_SECONDS = 60


def _number(value, *, positive=False):
    if isinstance(value, bool) or not isinstance(value, Real):
        return None
    try:
        result = float(value)
    except (ValueError, OverflowError, TypeError):
        return None
    if not math.isfinite(result) or abs(result) > MAX_CLOCK_SECONDS:
        return None
    if positive and result <= 0:
        return None
    return result


def _media_seconds(pts, time_base):
    value = _number(pts)
    base = _number(time_base, positive=True)
    if value is None or base is None or abs(value) > MAX_EXACT_COUNTER or base > 1:
        return None
    seconds = value * base
    return seconds if math.isfinite(seconds) and abs(seconds) <= MAX_CLOCK_SECONDS else None


def _rounded(value):
    return round(value, 6) if value is not None and math.isfinite(value) else None


class MediaTiming:
    """Collect numeric clocks only, with bounded counters and rolling gap samples.

    A backwards receive clock is rejected. A backwards media clock, or a media
    jump over 60 seconds, invalidates whole-window PTS comparisons. Missing or
    invalid PTS still permits receive-gap measurements and is counted explicitly.
    """

    def __init__(self, *, gap_samples=2048, frame_limit=MAX_FRAMES):
        if type(gap_samples) is not int or not 1 <= gap_samples <= MAX_GAP_SAMPLES:
            raise ValueError("Invalid bounded gap sample limit")
        if type(frame_limit) is not int or not 1 <= frame_limit <= MAX_FRAMES:
            raise ValueError("Invalid bounded frame limit")
        self._gaps = deque(maxlen=gap_samples)
        self._frame_limit = frame_limit
        self._count = self._invalid_receive = self._invalid_pts = 0
        self._valid_pts = self._pts_discontinuities = 0
        self._first = self._last = self._max_gap = None
        self._first_pts = self._last_pts = None
        self._first_pts_received = self._last_pts_received = None
        self._limit_reached = False

    def _increment(self, name):
        setattr(self, name, min(MAX_FRAMES, getattr(self, name) + 1))

    def observe(self, received_at, pts=None, time_base=None):
        if self._count >= self._frame_limit:
            self._limit_reached = True
            return False
        now = _number(received_at)
        if now is None or now < 0 or (self._last is not None and now < self._last):
            self._increment("_invalid_receive")
            return False
        if self._first is None:
            self._first = now
        if self._last is not None:
            gap = now - self._last
            self._gaps.append(gap)
            self._max_gap = gap if self._max_gap is None else max(self._max_gap, gap)
        self._last = now
        self._count += 1
        media = _media_seconds(pts, time_base)
        if media is None:
            self._increment("_invalid_pts")
            return True
        if self._last_pts is not None:
            step = media - self._last_pts
            if step < 0 or step > MAX_MEDIA_STEP_SECONDS:
                self._increment("_pts_discontinuities")
        if self._first_pts is None:
            self._first_pts, self._first_pts_received = media, now
        self._last_pts, self._last_pts_received = media, now
        self._valid_pts += 1
        return True

    def snapshot(self, *, window_started=None, window_ended=None):
        gaps = sorted(self._gaps)
        p95 = gaps[int((len(gaps) - 1) * .95)] if gaps else None
        span = self._last - self._first if self._count >= 2 else None
        comparable = self._valid_pts >= 2 and self._pts_discontinuities == 0
        pts_span = self._last_pts - self._first_pts if comparable else None
        pts_wall_span = self._last_pts_received - self._first_pts_received if comparable else None
        started, ended = _number(window_started), _number(window_ended)
        window = None
        if (started is not None and ended is not None and 0 <= started < ended
                and self._count and started <= self._first <= self._last <= ended):
            window = ended - started
        return {
            "frame_count": self._count,
            "received_span_seconds": _rounded(span),
            "mean_received_frame_rate": _rounded((self._count - 1) / span) if span else None,
            "inter_frame_gap_max_seconds": _rounded(self._max_gap),
            "inter_frame_gap_p95_seconds": _rounded(p95),
            "gap_samples_retained": len(gaps),
            "gap_samples_are_rolling": max(0, self._count - 1) > len(gaps),
            "invalid_receive_clock_frames": self._invalid_receive,
            "invalid_or_missing_media_pts_frames": self._invalid_pts,
            "valid_media_pts_frames": self._valid_pts,
            "media_pts_discontinuities": self._pts_discontinuities,
            "media_pts_clock_comparable": comparable,
            "media_pts_elapsed_seconds": _rounded(pts_span),
            "media_pts_receive_elapsed_seconds": _rounded(pts_wall_span),
            "media_pts_minus_receive_elapsed_seconds": _rounded(pts_span - pts_wall_span) if comparable else None,
            "media_pts_rate_per_wall_second": _rounded(pts_span / pts_wall_span) if pts_wall_span else None,
            "window_duration_seconds": _rounded(window),
            "frames_per_window_second": _rounded(self._count / window) if window else None,
            "observation_limit_reached": self._limit_reached,
        }


def playback_cadence_checks(audio, video):
    """Local receive-quality gates, not a perceptual lip-sync assessment.

    The clocks of different tracks are not compared: their RTP origins may
    differ. Each track must independently advance at real time. Audio uses the
    full window beginning at first sound, so a stalled last packet cannot hide
    behind a good average over the packets which did arrive.
    """
    def bounded(values, key, lower, upper):
        value = _number(values.get(key)) if isinstance(values, dict) else None
        return value is not None and lower <= value <= upper

    def valid(values):
        return (isinstance(values, dict)
                and values.get("media_pts_clock_comparable") is True
                and values.get("invalid_receive_clock_frames") == 0
                and values.get("invalid_or_missing_media_pts_frames") == 0
                and values.get("media_pts_discontinuities") == 0
                and values.get("observation_limit_reached") is False)

    return {
        "audio_clock_valid": valid(audio),
        "audio_clock_runs_at_real_time": bounded(audio, "media_pts_rate_per_wall_second", .95, 1.05),
        "audio_at_least_47_frames_per_full_second": bounded(audio, "frames_per_window_second", 47, 55),
        "audio_no_receive_gap_over_120ms": bounded(audio, "inter_frame_gap_max_seconds", 0, .12),
        "audio_receive_gap_p95_at_most_50ms": bounded(audio, "inter_frame_gap_p95_seconds", 0, .05),
        "video_clock_valid": valid(video),
        "video_clock_runs_at_real_time": bounded(video, "media_pts_rate_per_wall_second", .95, 1.05),
        "video_no_receive_gap_over_150ms": bounded(video, "inter_frame_gap_max_seconds", 0, .15),
    }


def model_window_metrics(before, after, elapsed):
    """Distinguish fresh model delivery from repeated RTP display frames."""
    before = before if isinstance(before, dict) else {}
    after = after if isinstance(after, dict) else {}
    elapsed = _number(elapsed, positive=True)

    def delta(key):
        start, end = _number(before.get(key)), _number(after.get(key))
        if start is None or end is None or not 0 <= start <= end:
            return None
        return end - start

    rendered = delta("rendered_model_frames")
    render_time = delta("model_render_seconds")
    fresh = delta("delivered_fresh_model_frames")
    return {
        "sample_seconds": _rounded(elapsed),
        "target_model_frame_rate": after.get("target_model_frame_rate", 20),
        "rendered_model_frames": _rounded(rendered),
        "model_render_seconds": _rounded(render_time),
        # Compute throughput is not a capacity benchmark; preparation and
        # buffer waits are excluded by the worker's model timer.
        "model_compute_frames_per_second": _rounded(rendered / render_time)
        if rendered is not None and render_time else None,
        "fresh_model_delivery_frames_per_second": _rounded(fresh / elapsed)
        if fresh is not None and elapsed else None,
        "delivered_fresh_model_frames": _rounded(fresh),
        "repeated_model_video_frames": _rounded(delta("repeated_model_video_frames")),
        "discarded_late_model_frames": _rounded(delta("discarded_late_model_frames")),
        "skipped_model_video_frames": _rounded(delta("skipped_model_video_frames")),
        "audio_clock_skipped_slots": _rounded(delta("audio_clock_skipped_slots")),
        "video_clock_skipped_slots": _rounded(delta("video_clock_skipped_slots")),
        "max_video_source_age_ms": _rounded(_number(after.get("max_video_source_age_ms"))),
        "max_audio_video_source_delta_ms": _rounded(_number(after.get("max_audio_video_source_delta_ms"))),
        "renderer_stalled": after.get("renderer_stalled") is not False,
        "video_delivery_stalled": after.get("video_delivery_stalled") is not False,
    }


def model_alignment_checks(metrics):
    def bounded(key, lower, upper):
        value = _number(metrics.get(key)) if isinstance(metrics, dict) else None
        return value is not None and lower <= value <= upper

    elapsed = _number(metrics.get("sample_seconds"), positive=True) if isinstance(metrics, dict) else None
    delivered = _number(metrics.get("delivered_fresh_model_frames")) if isinstance(metrics, dict) else None
    # Integer endpoint snapshots can miss one boundary frame in the declared
    # schedule. This is a one-frame count allowance, not a lower FPS target.
    target = metrics.get("target_model_frame_rate", 20) if isinstance(metrics, dict) else None
    fresh_at_target = (type(target) is int and 15 <= target <= 25
                       and elapsed is not None and elapsed >= 5 and delivered is not None
                       and math.floor(elapsed * target) - 1 <= delivered <= math.ceil(elapsed * 25) + 1)
    return {
        "target_fresh_model_delivery_with_one_boundary_frame_allowance": fresh_at_target,
        "max_video_source_age_at_most_120ms": bounded("max_video_source_age_ms", 0, 120),
        "max_audio_video_source_delta_at_most_160ms": bounded("max_audio_video_source_delta_ms", 0, 160),
        "no_skipped_audio_clock_slots": bounded("audio_clock_skipped_slots", 0, 0),
        "renderer_did_not_stall": isinstance(metrics, dict) and metrics.get("renderer_stalled") is False,
        "video_delivery_did_not_stall": isinstance(metrics, dict) and metrics.get("video_delivery_stalled") is False,
    }
