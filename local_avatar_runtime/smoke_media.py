"""Receive real local avatar media and measure it; never save portrait/media.

Run with D:/数字人/venv/Scripts/python.exe after the private worker is ready.
The report is diagnostic evidence, not a claim of browser autoplay, microphone
barge-in, audio intelligibility, perceptual lip-sync or production load quality.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path

if __package__:
    from .media_metrics import MediaTiming, playback_cadence_checks, model_window_metrics, model_alignment_checks
    from .avatar_profile import select_profile
else:
    from media_metrics import MediaTiming, playback_cadence_checks, model_window_metrics, model_alignment_checks
    from avatar_profile import select_profile


BASE = "http://127.0.0.1:8010"
PROTOCOL = "c-edu-local-avatar-v1"
SYNTHETIC_TEXT = (
    "我们来解一道C语言整数运算题。假设变量a是int类型，表达式是二十五除以三，再对三取余。"
    "除法和取余的优先级相同，应当从左到右计算。二十五和三都是整数，所以首先做整数除法。"
    "二十五除以三的商是八，余数是一，整数除法保留商八。接下来计算八对三取余。"
    "因为八等于三乘以二再加二，所以余数是二，最后a的值是二。"
    "不能把三对三取余先算成零，也不能把整数除法误算成小数。请你说一说每一步使用了什么规则。"
)
SYNTHETIC_FOLLOWUP_TEXT = (
    "现在回答刚才打断后的新追问：为什么二十五除以三不是八点三三，而是八？"
    "关键在于参加运算的两个数都是整数，C语言会执行整数除法，不会先产生小数再赋值。"
    "对这个正整数例子，三乘以八是二十四，还剩一，所以整数商是八。"
    "再用得到的八对三取余，三乘以二是六，还剩二，因此最终答案是二。"
    "如果希望得到小数结果，需要让参与除法的操作数具有浮点类型，而不只是把最后结果放进浮点变量。"
    "我们可以换一个小例子，七除以二的整数商是三，七对二取余得到一。"
    "这说明整数除法与取余描述的是两种不同的结果：除法求整数商，取余求余数。"
    "回到原表达式，先看运算符的优先级和结合方向，再看操作数类型，最后按顺序计算。"
    "这段解释是打断之后的新播报，不应该重新播放已经被取消的旧句子。"
)
RESUMED_UTTERANCE_ID = "smoke_c_integer_division_followup"


def percentile(values, fraction):
    if not values:
        return None
    values = sorted(values)
    return values[min(len(values) - 1, int((len(values) - 1) * fraction))]


def metrics(bucket):
    times = bucket["video_times"]
    span = times[-1] - times[0] if len(times) >= 2 else 0
    ended = time.monotonic()
    speech_audio = bucket["speech_window_audio_timing"]
    return {
        "video_frames": len(times), "video_span_seconds": round(span, 4),
        "received_video_fps": round((len(times) - 1) / span, 3) if span else None,
        "audio_frames": bucket["audio_frames"],
        "non_silent_audio_frames": bucket["non_silent_frames"],
        "audio_peak_normalized": round(bucket["audio_peak"], 6),
        "audio_rms_peak_normalized": round(bucket["audio_rms_peak"], 6),
        "mouth_mean_absolute_delta_p95": percentile(bucket["mouth_deltas"], .95),
        "mouth_mean_absolute_delta_mean": statistics.mean(bucket["mouth_deltas"]) if bucket["mouth_deltas"] else None,
        "outside_mouth_delta_p95": percentile(bucket["outside_deltas"], .95),
        "mouth_quantized_unique_frames": len(bucket["mouth_hashes"]),
        "first_non_silent_audio_delay_seconds": round(bucket["first_sound"] - bucket["started"], 4)
        if bucket["first_sound"] is not None else None,
        "receiver_error": bucket["receiver_error"],
        "video_receive_timing": bucket["video_timing"].snapshot(),
        "audio_receive_timing": bucket["audio_timing"].snapshot(),
        # Starts at the first actual non-silent received sample, not the speak
        # HTTP request or preparation; includes silent pauses after that point.
        "speech_window_audio_receive_timing": speech_audio.snapshot(
            window_started=bucket["first_sound"], window_ended=ended)
        if speech_audio is not None else None,
    }


def new_bucket():
    return {"started": time.monotonic(), "video_times": [], "audio_frames": 0,
            "non_silent_frames": 0, "audio_peak": 0.0, "audio_rms_peak": 0.0,
            "first_sound": None, "mouth_deltas": [], "outside_deltas": [],
            "mouth_hashes": set(), "receiver_error": None,
            "video_timing": MediaTiming(), "audio_timing": MediaTiming(),
            "speech_window_audio_timing": None, "visual_epoch": 0}


def begin_speech_window(bucket, now):
    """Measure mouth motion only after real received sound starts."""
    bucket["first_sound"] = now
    bucket["speech_window_audio_timing"] = MediaTiming()
    bucket["video_times"].clear()
    bucket["video_timing"] = MediaTiming()
    bucket["mouth_deltas"].clear()
    bucket["outside_deltas"].clear()
    bucket["mouth_hashes"].clear()
    # Do not compare the first speaking frame to the preparation frame.
    bucket["visual_epoch"] += 1


def speech_boundary_metrics(state, source_utf16_length):
    """Aggregate genuine word timing metadata without saving spoken text."""
    state = state if isinstance(state, dict) else {}
    source_valid = type(source_utf16_length) is int and 0 < source_utf16_length <= 8000
    source_utf16_length = source_utf16_length if source_valid else 0
    boundaries = state.get("speech_boundaries")
    present = isinstance(boundaries, list)
    boundaries = boundaries if present else []
    duration = state.get("duration_ms")
    duration_valid = type(duration) in {int, float} and 0 < duration <= 180000 and math.isfinite(duration)
    times, positions, word_times, sentence_end_times = [], [], [], []
    valid_offsets = present and source_valid and 0 < len(boundaries) <= 8000
    valid_times = valid_offsets and duration_valid
    word_count = sentence_end_count = phrase_start_count = phrase_end_count = 0
    phrase_source, opened, paired = 0, None, True
    has_phrases = any(isinstance(item, dict) and isinstance(item.get("name"), str)
                      and item.get("name") in {"phrase-start", "phrase-end"}
                      for item in boundaries)
    for boundary in boundaries:
        if not isinstance(boundary, dict):
            valid_offsets = valid_times = False
            continue
        position, length, offset = (boundary.get(key) for key in
                                    ("char_index", "length", "audio_offset_ms"))
        name = boundary.get("name")
        if not isinstance(name, str):
            valid_offsets = valid_times = paired = False
            continue
        if name == "word":
            word_count += 1
        elif name == "sentence-end":
            sentence_end_count += 1
            if has_phrases and (opened is not None or position != phrase_source):
                paired = False
        elif name == "phrase-start":
            phrase_start_count += 1
            end = boundary.get("char_end")
            if (opened is not None or type(position) is not int or position != phrase_source
                    or type(end) is not int or not position < end <= source_utf16_length):
                paired = False
            opened = (end, offset)
        elif name == "phrase-end":
            phrase_end_count += 1
            if (opened is None or position != opened[0]
                    or type(offset) not in {int, float} or type(opened[1]) not in {int, float}
                    or not offset > opened[1]):
                paired = False
            phrase_source, opened = position, None
        elif name != "sentence":
            valid_offsets = False
        endpoint = name in {"sentence-end", "phrase-end"}
        phrase_start = name == "phrase-start"
        if (type(position) is int and type(length) is int
                and (0 <= position < source_utf16_length and length == 0 if phrase_start else
                     0 < position <= source_utf16_length and length == 0 if endpoint else
                     length > 0 and 0 <= position < position + length <= source_utf16_length)):
            positions.append(position)
        else:
            valid_offsets = False
        if (type(offset) in {int, float} and duration_valid
                and 400 <= offset <= duration and math.isfinite(offset)):
            times.append(offset)
            if name == "word":
                word_times.append(offset)
            elif name == "sentence-end":
                sentence_end_times.append(offset)
        else:
            valid_times = False
    if has_phrases and (opened is not None or phrase_source != source_utf16_length
                        or not boundaries or not isinstance(boundaries[-1], dict)
                        or boundaries[-1].get("name") != "sentence-end"):
        paired = False
    return {
        "present": present, "count": len(boundaries), "word_count": word_count,
        "sentence_end_count": sentence_end_count,
        "phrase_start_count": phrase_start_count, "phrase_end_count": phrase_end_count,
        "phrase_spans_paired": paired,
        "source_utf16_length": source_utf16_length,
        "utf16_source_offsets_sane": bool(valid_offsets),
        "time_offsets_within_declared_pcm_and_400ms_lead": bool(valid_times),
        "time_offsets_monotonic": bool(valid_times) and all(a <= b for a, b in zip(times, times[1:])),
        "source_offsets_monotonic": bool(valid_offsets) and all(a <= b for a, b in zip(positions, positions[1:])),
        "multiple_distinct_word_times": word_count >= 2 and len(set(word_times)) >= 2,
        "multiple_distinct_sentence_end_times": sentence_end_count >= 2 and len(set(sentence_end_times)) >= 2,
        "first_audio_offset_ms": times[0] if times else None,
        "last_audio_offset_ms": times[-1] if times else None,
        "first_source_offset": positions[0] if positions else None,
        "last_source_offset": positions[-1] if positions else None,
    }


def speech_boundary_checks(metrics, mode="word"):
    final_key = "multiple_distinct_sentence_end_times" if mode == "sentence-end" else "multiple_distinct_word_times"
    return {key: metrics.get(key) is True for key in (
        "present", "utf16_source_offsets_sane", "time_offsets_within_declared_pcm_and_400ms_lead",
        "time_offsets_monotonic", "source_offsets_monotonic", "phrase_spans_paired", final_key)}


def face_geometry(root):
    """Read only bounded, non-private preparation metadata, never image pixels."""
    try:
        _, info, _ = select_profile(root)
        size, box = info["size"], info["face_box"]
        if (len(size) != 2 or len(box) != 4
                or not all(type(value) is int for value in size + box)
                or not (size[0] > 0 and size[1] > 0 and 0 <= box[0] < box[2] <= size[0]
                        and 0 <= box[1] < box[3] <= size[1])):
            return None
        return size, box
    except (OSError, ValueError, KeyError, TypeError):
        return None


async def run(root, sample_seconds):
    # These packages are from the isolated avatar venv, not the teaching backend.
    import aiohttp
    import cv2
    import numpy as np
    from aiortc import RTCPeerConnection, RTCConfiguration, RTCSessionDescription
    from aiortc.mediastreams import MediaStreamError

    pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    media_tasks, tracks = [], []
    first_video, first_audio = asyncio.Event(), asyncio.Event()
    geometry = face_geometry(root)
    buckets = {name: new_bucket() for name in ("idle", "speech", "interrupted", "after_tail", "resumed")}
    stage = "idle"
    sid = None
    profile = None
    boundary_mode = "word"
    report = {"test": "local-avatar-real-media", "stun_servers": [], "media_saved": False,
              "synthetic_data_only": True, "passed": False, "completed": False,
              "mouth_region_source": "prepared_face_box" if geometry else "heuristic_unverified"}

    def crops(frame):
        image = frame.to_ndarray(format="bgr24")
        if profile and profile.get("layout") == "rgb-alpha-side-by-side-v1":
            if image.shape[:2] != (profile["height"], profile["width"] * 2):
                raise RuntimeError("Packed avatar frame geometry mismatch")
            image = image[:, :profile["width"]]
        height, width = image.shape[:2]
        if geometry:
            (old_width, old_height), (x1, y1, x2, y2) = geometry
            x1, x2 = x1 * width / old_width, x2 * width / old_width
            y1, y2 = y1 * height / old_height, y2 * height / old_height
        else:
            # This is merely a fallback metric. It cannot pass the mouth-motion
            # acceptance criterion unless the prepared face box is available.
            x1, x2, y1, y2 = .22 * width, .78 * width, .14 * height, .48 * height
        face_width, face_height = x2 - x1, y2 - y1
        def region(y_start, y_end):
            left = max(0, min(width - 1, round(x1 + .2 * face_width)))
            right = max(left + 1, min(width, round(x2 - .2 * face_width)))
            top = max(0, min(height - 1, round(y1 + y_start * face_height)))
            bottom = max(top + 1, min(height, round(y1 + y_end * face_height)))
            gray = cv2.cvtColor(image[top:bottom, left:right], cv2.COLOR_BGR2GRAY)
            return cv2.resize(gray, (64, 32), interpolation=cv2.INTER_AREA).astype(np.float32) / 255
        return region(.58, .90), region(.10, .32)

    async def receive_video(track):
        previous_mouth = previous_outside = None
        previous_bucket, previous_epoch = None, None
        try:
            while True:
                frame = await track.recv()
                now = time.monotonic()
                bucket = buckets[stage]
                bucket["video_times"].append(now)
                bucket["video_timing"].observe(now, frame.pts, frame.time_base)
                first_video.set()
                mouth, outside = crops(frame)
                bucket["mouth_hashes"].add(hashlib.sha256((mouth * 31).astype(np.uint8).tobytes()).hexdigest())
                if previous_mouth is not None and previous_bucket is bucket and previous_epoch == bucket["visual_epoch"]:
                    bucket["mouth_deltas"].append(round(float(np.mean(np.abs(mouth - previous_mouth))), 6))
                    bucket["outside_deltas"].append(round(float(np.mean(np.abs(outside - previous_outside))), 6))
                previous_mouth, previous_outside = mouth, outside
                previous_bucket, previous_epoch = bucket, bucket["visual_epoch"]
        except (asyncio.CancelledError, MediaStreamError):
            pass
        except Exception as error:
            buckets[stage]["receiver_error"] = type(error).__name__

    async def receive_audio(track):
        try:
            while True:
                frame = await track.recv()
                now = time.monotonic()
                samples = frame.to_ndarray()
                audio = samples.astype(np.float32)
                if samples.dtype.kind in "iu":
                    # aiortc receives signed PCM; do not mistake raw int16
                    # values for floating normalized energy.
                    audio /= max(abs(np.iinfo(samples.dtype).min), np.iinfo(samples.dtype).max)
                peak = float(np.max(np.abs(audio))) if audio.size else 0.0
                rms = float(np.sqrt(np.mean(audio * audio))) if audio.size else 0.0
                bucket = buckets[stage]
                bucket["audio_timing"].observe(now, frame.pts, frame.time_base)
                bucket["audio_frames"] += 1
                bucket["audio_peak"] = max(bucket["audio_peak"], peak)
                bucket["audio_rms_peak"] = max(bucket["audio_rms_peak"], rms)
                if math.isfinite(rms) and rms >= .004:
                    bucket["non_silent_frames"] += 1
                    if bucket["first_sound"] is None:
                        begin_speech_window(bucket, now)
                if bucket["speech_window_audio_timing"] is not None:
                    bucket["speech_window_audio_timing"].observe(now, frame.pts, frame.time_base)
                first_audio.set()
        except (asyncio.CancelledError, MediaStreamError):
            pass
        except Exception as error:
            buckets[stage]["receiver_error"] = type(error).__name__

    @pc.on("track")
    def on_track(track):
        tracks.append(track)
        if track.kind == "video":
            media_tasks.append(asyncio.create_task(receive_video(track)))
        elif track.kind == "audio":
            media_tasks.append(asyncio.create_task(receive_audio(track)))

    timeout = aiohttp.ClientTimeout(total=50, connect=3)
    async with aiohttp.ClientSession(timeout=timeout, trust_env=False) as client:
        async def request(path, body=None):
            method = "GET" if path == "/local/health" else "POST"
            async with client.request(method, BASE + path, json=body, allow_redirects=False) as response:
                if response.status != 200 or "application/json" not in response.headers.get("content-type", ""):
                    raise RuntimeError("Local worker request failed")
                data = await response.content.read(131073)
                if len(data) > 131072:
                    raise RuntimeError("Local worker response exceeded limit")
                result = json.loads(data)
                if not isinstance(result, dict):
                    raise RuntimeError("Local worker protocol mismatch")
                return result

        async def state():
            return await request("/local/status", {"sessionid": sid})

        async def sample(seconds, expected_generation):
            statuses = []
            until = time.monotonic() + seconds
            while time.monotonic() < until:
                value = await state()
                statuses.append({key: value.get(key) for key in
                                 ("generation", "utterance_id", "status", "speaking", "event_seq")})
                await asyncio.sleep(min(.2, max(0, until - time.monotonic())))
            return statuses, all(value["generation"] == expected_generation for value in statuses)

        async def quality_window(seconds, expected_generation):
            # Numeric diagnostics are sampled only at endpoints. No model
            # tensors, waveform, portrait pixels or narration are retained.
            initial = await state()
            began = time.monotonic()
            statuses, valid_generation = await sample(seconds, expected_generation)
            final = await state()
            elapsed = time.monotonic() - began
            model_metrics = model_window_metrics(initial.get("pipeline_diagnostics"),
                                                 final.get("pipeline_diagnostics"), elapsed)
            return statuses, valid_generation, model_metrics

        try:
            health = await request("/local/health")
            report["initial_health"] = {key: health.get(key) for key in ("ready", "protocol", "provider", "local_only")}
            if report["initial_health"] != {"ready": True, "protocol": PROTOCOL, "provider": "musetalk", "local_only": True}:
                raise RuntimeError("Local worker not ready or protocol mismatch")
            profile = health.get("profile")
            if profile is not None:
                _, _, expected_profile = select_profile(root)
                if profile != expected_profile:
                    raise RuntimeError("Local worker profile mismatch")
                report["profile"] = expected_profile
                boundary_mode = "sentence-end" if profile["voice"] == "personal-gpt-sovits" else "word"
            report["boundary_mode"] = boundary_mode
            pc.addTransceiver("audio", direction="recvonly")
            pc.addTransceiver("video", direction="recvonly")
            before = time.monotonic()
            await pc.setLocalDescription(await pc.createOffer())
            answer = await request("/offer", {"sdp": pc.localDescription.sdp, "type": "offer"})
            sid = answer.get("sessionid")
            if not isinstance(sid, str) or not sid:
                raise RuntimeError("Local worker did not return a session")
            await pc.setRemoteDescription(RTCSessionDescription(answer["sdp"], answer["type"]))
            await asyncio.wait_for(asyncio.gather(first_video.wait(), first_audio.wait()), 30)
            report["first_audio_video_wait_seconds"] = round(time.monotonic() - before, 4)
            # Discard negotiation/startup frames before sustained FPS sampling.
            buckets["idle"] = new_bucket()
            await sample(sample_seconds, 0)
            report["idle_media"] = metrics(buckets["idle"])

            stage = "speech"
            buckets[stage] = new_bucket()
            accepted = await request("/local/speak", {"sessionid": sid, "text": SYNTHETIC_TEXT,
                        "utterance_id": "smoke_c_integer_division", "generation": 0})
            if accepted.get("ok") is not True:
                raise RuntimeError("Local speech rejected")
            # Start the real-playback window from received non-silent samples,
            # not the HTTP acknowledgement or model warmup timing.
            speech_deadline = time.monotonic() + 60
            while buckets["speech"]["first_sound"] is None:
                if time.monotonic() >= speech_deadline:
                    raise RuntimeError("No non-silent synthesized audio received")
                if (await state()).get("status") == "error":
                    raise RuntimeError("Local speech synthesis failed")
                await asyncio.sleep(.1)
            # The receiver starts both visual and audio windows at real sound.
            speech_start = await state()
            speech_source_length = len(SYNTHETIC_TEXT.encode("utf-16-le")) // 2
            report["speech_boundary_window_start"] = speech_boundary_metrics(speech_start, speech_source_length)
            speech_states, generation_zero, report["speech_model_window"] = await quality_window(sample_seconds, 0)
            report["speech_media"] = metrics(buckets["speech"])
            report["speech_statuses"] = speech_states
            before_interrupt = await state()
            report["speech_boundary_window_end"] = speech_boundary_metrics(before_interrupt, speech_source_length)
            report["interrupt_was_during_speech"] = before_interrupt.get("status") == "speaking"

            stage = "interrupted"
            buckets[stage] = new_bucket()
            before = time.monotonic()
            interrupted = await request("/local/interrupt", {"sessionid": sid, "generation": 1})
            report["interrupt_ack_seconds"] = round(time.monotonic() - before, 4)
            report["interrupt_acknowledged"] = interrupted.get("ok") is True
            tail_states, generation_one_tail = await sample(1.0, 1)
            stage = "after_tail"
            buckets[stage] = new_bucket()
            stopped_states, generation_one = await sample(max(2.0, sample_seconds - 1.0), 1)
            report["interrupt_statuses"] = tail_states + stopped_states
            report["interrupted_media"] = metrics(buckets["interrupted"])
            report["after_interrupt_tail_media"] = metrics(buckets["after_tail"])
            report["generation_never_reverted"] = generation_zero and generation_one_tail and generation_one

            # A successful cancellation is not sufficient: the same connection
            # must produce new audio-driven media for a new generation-1 answer.
            stage = "resumed"
            buckets[stage] = new_bucket()
            accepted = await request("/local/speak", {"sessionid": sid, "text": SYNTHETIC_FOLLOWUP_TEXT,
                        "utterance_id": RESUMED_UTTERANCE_ID, "generation": 1})
            if accepted.get("ok") is not True:
                raise RuntimeError("Resumed synthetic follow-up was rejected")
            resumed_deadline = time.monotonic() + 60
            resumed_wait_states = []
            while buckets["resumed"]["first_sound"] is None:
                if time.monotonic() >= resumed_deadline:
                    raise RuntimeError("No non-silent resumed audio received")
                value = await state()
                resumed_wait_states.append({key: value.get(key) for key in
                                           ("generation", "utterance_id", "status", "speaking", "event_seq")})
                if value.get("generation") != 1 or value.get("utterance_id") != RESUMED_UTTERANCE_ID:
                    raise RuntimeError("Resumed playback reverted to an old generation or utterance")
                if value.get("status") == "error":
                    raise RuntimeError("Resumed speech synthesis failed")
                await asyncio.sleep(.1)
            resumed_start = await state()
            resumed_wait_states.append({key: resumed_start.get(key) for key in
                                       ("generation", "utterance_id", "status", "speaking", "event_seq")})
            report["resumed_declared_duration_ms"] = resumed_start.get("duration_ms")
            resumed_source_length = len(SYNTHETIC_FOLLOWUP_TEXT.encode("utf-16-le")) // 2
            report["resumed_boundary_window_start"] = speech_boundary_metrics(resumed_start, resumed_source_length)
            resumed_states, generation_one_resumed, report["resumed_model_window"] = await quality_window(sample_seconds, 1)
            report["resumed_media"] = metrics(buckets["resumed"])
            report["resumed_statuses"] = resumed_wait_states + resumed_states
            report["resumed_only_new_utterance"] = bool(report["resumed_statuses"]) and all(
                value["generation"] == 1 and value["utterance_id"] == RESUMED_UTTERANCE_ID
                for value in report["resumed_statuses"])
            report["generation_never_reverted"] = report["generation_never_reverted"] and generation_one_resumed
            resumed_final = await state()
            report["resumed_boundary_window_end"] = speech_boundary_metrics(resumed_final, resumed_source_length)
            await request("/local/close", {"sessionid": sid})
            sid = None
            health_after = await request("/local/health")
            report["close_then_health_ready"] = health_after.get("ready") is True and health_after.get("protocol") == PROTOCOL
            report["completed"] = True

            idle, speech, resumed = report["idle_media"], report["speech_media"], report["resumed_media"]
            idle_motion = idle["mouth_mean_absolute_delta_p95"] or 0
            speech_motion = speech["mouth_mean_absolute_delta_p95"] or 0
            resumed_motion = resumed["mouth_mean_absolute_delta_p95"] or 0
            resumed_duration = report["resumed_declared_duration_ms"]
            checks = {
                "received_audio_and_video": first_audio.is_set() and first_video.is_set(),
                "sustained_video_sample_at_least_five_seconds": speech["video_span_seconds"] >= 5,
                "non_silent_speech_received": speech["non_silent_audio_frames"] > 0,
                "speech_fps_at_least_15": (speech["received_video_fps"] or 0) >= 15,
                "mouth_motion_above_idle_compression_noise": geometry is not None
                    and speech_motion > max(.003, idle_motion * 2 + .001)
                    and speech["mouth_quantized_unique_frames"] >= 4,
                "mid_speech_interrupt_acknowledged": report["interrupt_acknowledged"] and report["interrupt_was_during_speech"],
                "interrupted_generation_never_reverted": report["generation_never_reverted"],
                "no_non_silent_audio_after_one_second_tail": report["after_interrupt_tail_media"]["non_silent_audio_frames"] == 0,
                "resumed_video_sample_at_least_five_seconds": resumed["video_span_seconds"] >= 5,
                "resumed_non_silent_speech_received": resumed["non_silent_audio_frames"] > 0,
                "resumed_audio_and_video_received": resumed["audio_frames"] > 0 and resumed["video_frames"] > 0,
                "resumed_fps_at_least_15": (resumed["received_video_fps"] or 0) >= 15,
                "resumed_mouth_motion_above_idle_compression_noise": geometry is not None
                    and resumed_motion > max(.003, idle_motion * 2 + .001)
                    and resumed["mouth_quantized_unique_frames"] >= 4,
                "resumed_generation_one_and_only_new_utterance": report["resumed_only_new_utterance"],
                "resumed_utterance_duration_at_least_15_seconds": type(resumed_duration) in {int, float}
                    and math.isfinite(resumed_duration) and resumed_duration >= 15000,
                "worker_health_after_close": report["close_then_health_ready"],
                "receivers_had_no_errors": all(value["receiver_error"] is None for value in buckets.values()),
                "speaking_windows_had_no_worker_errors": all(value["status"] != "error"
                    for value in speech_states + resumed_states),
            }
            report["checks"] = checks
            report["basic_media_passed"] = all(checks.values())
            report["cadence_checks"] = {
                name: playback_cadence_checks(value["speech_window_audio_receive_timing"],
                                              value["video_receive_timing"])
                for name, value in (("speech", speech), ("resumed", resumed))
            }
            report["receive_cadence_passed"] = all(
                all(values.values()) for values in report["cadence_checks"].values())
            report["model_alignment_checks"] = {
                name: model_alignment_checks(report[name + "_model_window"])
                for name in ("speech", "resumed")
            }
            report["model_alignment_passed"] = all(
                all(values.values()) for values in report["model_alignment_checks"].values())
            report["speech_boundary_checks"] = {
                name + "_" + endpoint: speech_boundary_checks(report[name + "_boundary_window_" + endpoint], boundary_mode)
                for name in ("speech", "resumed") for endpoint in ("start", "end")
            }
            report["speech_boundaries_passed"] = all(
                all(values.values()) for values in report["speech_boundary_checks"].values())
            report["passed"] = (report["basic_media_passed"] and report["receive_cadence_passed"]
                                and report["model_alignment_passed"] and report["speech_boundaries_passed"])
        except Exception as error:
            # Never dump local service response bodies, SDP, photos or config.
            report["error_type"] = type(error).__name__
            report["error"] = str(error) if type(error) is RuntimeError else "Media smoke test failed; inspect isolated runtime diagnostics."
        finally:
            if sid:
                try:
                    await request("/local/close", {"sessionid": sid})
                    report["failure_cleanup_requested"] = True
                except Exception:
                    report["failure_cleanup_requested"] = False
            for track in tracks:
                track.stop()
            for task in media_tasks:
                task.cancel()
            await asyncio.gather(*media_tasks, return_exceptions=True)
            await pc.close()
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("D:/数字人"))
    parser.add_argument("--seconds", type=float, default=6.0, help="Each sustained receive window; minimum 6 seconds")
    parser.add_argument("--output", type=Path, help="JSON path, restricted to root/logs")
    args = parser.parse_args()
    root = args.root.resolve()
    logs = (root / "logs").resolve()
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output = (args.output or logs / f"media-smoke-{timestamp}.json").resolve()
    if not output.is_relative_to(logs):
        parser.error("--output must be inside the selected avatar root/logs directory")
    if not math.isfinite(args.seconds) or not 6 <= args.seconds <= 45:
        parser.error("--seconds must be between 6 and 45")
    try:
        report = asyncio.run(run(root, args.seconds))
    except (ImportError, ModuleNotFoundError) as error:
        report = {"test": "local-avatar-real-media", "passed": False, "completed": False,
                  "error_type": type(error).__name__, "error": "Required isolated avatar dependencies are not installed."}
    report["timestamp_utc"] = datetime.now(timezone.utc).isoformat()
    report["limitations"] = [
        "Measured receiver FPS is not browser display FPS or a multi-user capacity benchmark.",
        "Mouth-region changes do not validate lip-sync timing, pronunciation or natural gestures.",
        "Interrupt state and received audio are measured; browser autoplay, microphone and AEC are not tested.",
        "No audio/video recordings or portrait pixels are saved; only aggregate metrics and synthetic event metadata.",
        "A one-second received-audio tail allowance is a test bound, not a promise of instantaneous network audio removal.",
        "Additive receive-gap and within-track PTS diagnostics do not verify continuous browser audio playback or perceptual lip sync.",
        "Speech-window audio metrics exclude preparation; whole-bucket timing may include preparation. Gap P95 uses at most 2048 rolling numeric samples.",
        "Cadence gates are stricter local single-session receive bounds, not acoustic or visual proof of lip synchronization.",
        "Fresh model-frame delivery and PCM-source alignment are tested separately from RTP FPS; held frames do not count as fresh generation.",
    ]
    logs.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"passed": report["passed"], "completed": report["completed"], "report": str(output)}, ensure_ascii=False))
    raise SystemExit(0 if report["passed"] else 2)


if __name__ == "__main__":
    main()
