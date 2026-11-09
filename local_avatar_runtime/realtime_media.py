"""Sample-indexed local media scheduling, independent of CUDA / AV / COM.

The audio track owns a continuous 20 ms RTP clock. Model frames refer to the
same original PCM samples; late video is discarded, never allowed to slow PCM.
Numbers here are scheduling diagnostics, not perceptual lip-sync validation.
"""
from __future__ import annotations

import math
import threading
import time
from collections import deque
from fractions import Fraction


SAMPLE_RATE = 16000
AUDIO_SAMPLES = 320
VIDEO_SAMPLES = 640
MAX_AUDIO_SAMPLES = SAMPLE_RATE * 180
STARTUP_FRAMES = 16  # Genuine model frames (~0.89 s at 18 FPS), not RTP repeats.
MAX_VIDEO_FRAMES = 48
MAX_VIDEO_AGE_FRAMES = 6  # Stop narration rather than hold an obsolete mouth indefinitely.
MODEL_FRAME_RATE = 18  # Leave headroom below measured ~19-21 FPS; PCM stays 50 Hz.


class RealtimeClock:
    """One monotonic origin for both tracks, with no post-stall catch-up burst."""

    def __init__(self, now=time.monotonic):
        self.now = now
        self.origin = None
        self.indices = {"audio": -1, "video": -1}
        self.skipped = {"audio": 0, "video": 0}
        self.lock = threading.Lock()

    def reserve(self, kind):
        if kind not in self.indices:
            raise ValueError("Unsupported media kind")
        period = .02 if kind == "audio" else .04
        with self.lock:
            now = self.now()
            if not math.isfinite(now):
                raise ValueError("Invalid monotonic media clock")
            if self.origin is None:
                self.origin = now
            previous = self.indices[kind]
            # Small normal jitter uses the scheduled next slot. A missed slot
            # is skipped instead of sending old PCM rapidly to catch up.
            index = max(previous + 1, int(max(0, now - self.origin) / period))
            self.skipped[kind] += max(0, index - previous - 1)
            self.indices[kind] = index
            deadline = self.origin + index * period
            pts = index * (AUDIO_SAMPLES if kind == "audio" else 3600)
            base = Fraction(1, SAMPLE_RATE if kind == "audio" else 90000)
            return index, max(0, deadline - now), pts, base

    def snapshot(self):
        with self.lock:
            return {f"{kind}_clock_skipped_slots": count for kind, count in self.skipped.items()}


class SynchronizedMedia:
    """One utterance's bounded PCM/video buffer fenced by Playback's identity.

    Caller publishes model frames in increasing source-sample order. Audio
    delivery never waits for the renderer after the genuine startup buffer.
    All returned frames/events are copied or constructed by the caller; nothing
    is relabelled as a different generation or retained after cancellation.
    """

    def __init__(self, playback, *, startup_frames=STARTUP_FRAMES,
                 max_video_frames=MAX_VIDEO_FRAMES, max_age_frames=MAX_VIDEO_AGE_FRAMES):
        if (type(startup_frames) is not int or type(max_video_frames) is not int
                or not 1 <= startup_frames <= max_video_frames <= 128
                or type(max_age_frames) is not int or not 1 <= max_age_frames <= 25):
            raise ValueError("Invalid bounded media buffer")
        self.playback = playback
        self.condition = threading.Condition(playback.lock)
        self.startup_frames = startup_frames
        self.max_video_frames = max_video_frames
        self.max_age_frames = max_age_frames
        self.audio_data = None
        self.metadata = None
        self.pending = deque()
        self.start_audio_tick = None
        self.last_video = None
        self.last_video_index = -1
        self.highest_rendered_index = -1
        self.last_audio_source_sample = -1
        self.render_finished = False
        self.stats = {}

    def _reset(self):
        self.audio_data = self.metadata = None
        self.pending.clear()
        self.start_audio_tick = None
        self.last_video = None
        self.last_video_index = self.highest_rendered_index = -1
        self.last_audio_source_sample = -1
        self.render_finished = False
        self.condition.notify_all()

    def cancel(self):
        with self.condition:
            self._reset()

    def prepare(self, audio_data, metadata):
        length = len(audio_data)
        if not AUDIO_SAMPLES <= length <= MAX_AUDIO_SAMPLES or length % AUDIO_SAMPLES:
            raise ValueError("Speech PCM exceeds bounded media duration")
        with self.condition:
            if not self.playback.current(metadata):
                return False
            self._reset()
            self.audio_data = audio_data
            self.metadata = {**metadata, "duration_ms": length * 1000 // SAMPLE_RATE}
            self.stats = {
                "rendered_model_frames": 0, "delivered_fresh_model_frames": 0,
                "repeated_model_video_frames": 0, "skipped_model_video_frames": 0,
                "discarded_late_model_frames": 0, "max_video_source_age_ms": 0,
                "max_audio_video_source_delta_ms": 0, "audio_speech_frames_sent": 0,
                "model_render_seconds": 0.0, "whisper_feature_seconds": 0.0,
                "whisper_feature_passes": 0, "renderer_stalled": False,
                "video_delivery_stalled": False,
                "startup_rendered_frames_required": self.startup_frames,
                "max_buffered_model_frames": 0,
                "target_model_frame_rate": MODEL_FRAME_RATE,
            }
            return True

    def current(self, metadata):
        with self.condition:
            return (self.metadata is not None and self.playback.current(metadata)
                    and self.metadata["utterance_id"] == metadata.get("utterance_id"))

    def add_feature_time(self, seconds, metadata):
        with self.condition:
            if self.current(metadata) and math.isfinite(seconds) and seconds >= 0:
                self.stats["whisper_feature_seconds"] += seconds
                self.stats["whisper_feature_passes"] += 1

    def add_render_time(self, seconds, metadata):
        with self.condition:
            if self.current(metadata) and math.isfinite(seconds) and seconds >= 0:
                self.stats["model_render_seconds"] += seconds

    def publish(self, source_index, frame, metadata):
        if type(source_index) is not int or source_index < 0:
            raise ValueError("Invalid model source index")
        with self.condition:
            while self.current(metadata) and len(self.pending) >= self.max_video_frames:
                self.condition.wait(.05)
            if not self.current(metadata):
                return False
            if source_index <= self.highest_rendered_index:
                raise ValueError("Model output source index must be increasing")
            self.highest_rendered_index = source_index
            self.stats["rendered_model_frames"] += 1
            wanted = max(0, self.last_audio_source_sample // VIDEO_SAMPLES)
            if self.start_audio_tick is not None and source_index < wanted - self.max_age_frames:
                self.stats["discarded_late_model_frames"] += 1
                return True
            self.pending.append((source_index, frame))
            self.stats["max_buffered_model_frames"] = max(
                self.stats["max_buffered_model_frames"], len(self.pending))
            self.condition.notify_all()
            return True

    def finish_render(self, metadata):
        with self.condition:
            if self.current(metadata):
                self.render_finished = True
                self.condition.notify_all()

    def fail(self, metadata):
        with self.condition:
            if self.playback.current(metadata):
                self.playback.notify({**metadata, "status": "error"})
                self._reset()

    def audio(self, tick):
        """Return original 320-sample PCM or None for *new* idle zero PCM."""
        with self.condition:
            if self.metadata is None or not self.playback.current(self.metadata):
                if self.metadata is not None:
                    self._reset()
                return None, None
            if self.start_audio_tick is None:
                if len(self.pending) < self.startup_frames and not self.render_finished:
                    return None, None
                if not self.pending:
                    return None, None
                # Start on the 40 ms video boundary; the shared RTP origin
                # makes source frame 0 coincide with PCM sample 0.
                self.start_audio_tick = (tick + 1) // 2 * 2
            source_sample = (tick - self.start_audio_tick) * AUDIO_SAMPLES
            if source_sample < 0:
                return None, None
            if source_sample >= len(self.audio_data):
                # An event-loop stall that skipped the final source packet is
                # not successful completion. Never invent a heard end event.
                if self.playback.status != "ended":
                    self.fail(dict(self.metadata))
                else:
                    self._reset()
                return None, None
            wanted = source_sample // VIDEO_SAMPLES
            # A bounded hold is honest degradation. A stalled renderer must
            # visibly fail rather than pretend 25 repeated frames mean sync.
            renderer_stalled = wanted - self.highest_rendered_index > self.max_age_frames
            delivery_stalled = wanted - self.last_video_index > self.max_age_frames
            if renderer_stalled or delivery_stalled:
                self.stats["renderer_stalled"] = renderer_stalled
                self.stats["video_delivery_stalled"] = delivery_stalled
                metadata = dict(self.metadata)
                self.fail(metadata)
                return None, None
            self.last_audio_source_sample = source_sample
            event = dict(self.metadata)
            if source_sample == 0 or self.playback.status == "preparing":
                event["status"] = "start"
            if source_sample + AUDIO_SAMPLES >= len(self.audio_data):
                event["status"] = "end"
            self.stats["audio_speech_frames_sent"] += 1
            if self.last_video_index >= 0:
                delta = abs(source_sample - self.last_video_index * VIDEO_SAMPLES) * 1000 // SAMPLE_RATE
                self.stats["max_audio_video_source_delta_ms"] = max(
                    self.stats["max_audio_video_source_delta_ms"], delta)
            return self.audio_data[source_sample:source_sample + AUDIO_SAMPLES], event

    def video(self, tick):
        """Choose the freshest same-utterance frame not ahead of source PCM."""
        with self.condition:
            if (self.metadata is None or not self.playback.current(self.metadata)
                    or self.start_audio_tick is None):
                return None
            wanted = (tick * 2 - self.start_audio_tick) // 2
            if wanted < 0:
                return None
            chosen = None
            removed = 0
            while self.pending and self.pending[0][0] <= wanted:
                chosen = self.pending.popleft()
                removed += 1
            if chosen is not None:
                self.stats["skipped_model_video_frames"] += max(0, removed - 1)
                self.last_video_index, self.last_video = chosen
                self.stats["delivered_fresh_model_frames"] += 1
                self.condition.notify_all()
            elif self.last_video is not None:
                self.stats["repeated_model_video_frames"] += 1
            if self.last_video is None:
                return None
            age_frames = max(0, wanted - self.last_video_index)
            self.stats["max_video_source_age_ms"] = max(
                self.stats["max_video_source_age_ms"], age_frames * 40)
            if age_frames > self.max_age_frames:
                return None
            return self.last_video

    def snapshot(self):
        with self.condition:
            result = dict(self.stats)
            for key in ("model_render_seconds", "whisper_feature_seconds"):
                if key in result:
                    result[key] = round(result[key], 6)
            result["buffered_model_frames"] = len(self.pending)
            result["active_pcm_samples"] = len(self.audio_data) if self.audio_data is not None else 0
            result["audio_started"] = self.start_audio_tick is not None
            result["render_complete"] = self.render_finished
            return result


def feature_windows(audio_samples, *, block_seconds=28, context_seconds=1):
    """Whisper's fixed 30 s encoder is amortized once per overlapping block.

    Returned ranges are PCM sample indices: source begin/end and model context
    begin/end. No waveform or feature tensor is copied or cached by this helper.
    """
    if type(audio_samples) is not int or not 1 <= audio_samples <= MAX_AUDIO_SAMPLES:
        raise ValueError("Invalid bounded PCM length")
    if (type(block_seconds) is not int or type(context_seconds) is not int
            or not 1 <= block_seconds <= 28 or not 0 <= context_seconds <= 1
            or block_seconds + context_seconds * 2 > 30):
        raise ValueError("Invalid Whisper block geometry")
    block = block_seconds * SAMPLE_RATE
    context = context_seconds * SAMPLE_RATE
    return [(begin, min(audio_samples, begin + block), max(0, begin - context),
             min(audio_samples, begin + block + context))
            for begin in range(0, audio_samples, block)]


def model_source_indices(audio_samples, *, model_fps=MODEL_FRAME_RATE):
    """Select genuine model frames on the original 25 Hz PCM/video source grid.

    The default 18 FPS leaves GPU headroom on this laptop. The 25 Hz transport
    holds the preceding same-source frame for at most 40 ms at this setting;
    neither audio samples nor the video source time are slowed or compressed.
    """
    if (type(audio_samples) is not int or not 1 <= audio_samples <= MAX_AUDIO_SAMPLES
            or type(model_fps) is not int or not 1 <= model_fps <= 25):
        raise ValueError("Invalid bounded model frame rate")
    frames = (audio_samples * model_fps + SAMPLE_RATE - 1) // SAMPLE_RATE
    last_source = (audio_samples - 1) // VIDEO_SAMPLES
    return [min(last_source, index * 25 // model_fps) for index in range(frames)]


def feature_indices(source_frame, context_begin, feature_length):
    """Use MuseTalk's [2 left, 3 right] 50 Hz window at the exact PCM index."""
    if (type(source_frame) is not int or source_frame < 0
            or type(context_begin) is not int or context_begin < 0 or context_begin % AUDIO_SAMPLES
            or type(feature_length) is not int or not 1 <= feature_length <= 1500):
        raise ValueError("Invalid aligned Whisper feature window")
    center = source_frame * 2 - context_begin // AUDIO_SAMPLES
    return [min(feature_length - 1, max(0, index)) for index in range(center - 4, center + 6)]
