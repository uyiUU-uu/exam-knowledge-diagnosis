"""Private local MuseTalk/WebRTC runtime. Deliberately not upstream's public app.

All media rendering and speech stay on this PC. The authenticated education API
is the only signalling client. No static files, recordings, uploads, LLM, CORS,
external STUN, avatar path parameters, or provider credentials are accepted.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import queue
import threading
import sys
import time
import types
import uuid
from bisect import bisect_left
from pathlib import Path
from types import SimpleNamespace

from control import Playback
from realtime_media import (AUDIO_SAMPLES, MODEL_FRAME_RATE, SAMPLE_RATE, VIDEO_SAMPLES,
                            RealtimeClock, SynchronizedMedia,
                            feature_indices, feature_windows, model_source_indices)
from windows_speech import synthesize
from avatar_profile import select_profile, motion_range
from temporal_alpha import stabilize_alpha_frames
from avatar_memory import compact_stable_pose_cache
from prepared_speech import PreparedSpeechSlot
from motion_library import (CUES, empty_motion_descriptor, load_motion_manifest,
                            load_motion_cache, motion_frame_index, plan_motion)

# Model batching does not control the audio clock. Whisper extraction is now
# amortized over overlapping waveform blocks, not repeated for every batch.
RENDER_BATCH_SIZE = 8


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path("D:/数字人"))
    args = parser.parse_args()
    root = args.root.resolve()
    avatar_directory, avatar_info, profile = select_profile(root)
    for name, directory in {"HF_HOME": "huggingface", "TORCH_HOME": "torch"}.items():
        os.environ[name] = str(root / "cache" / directory)
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.chdir(root / "LiveTalking")
    sys.path.insert(0, str(root / "LiveTalking"))
    import torch
    import numpy as np
    import cv2
    from aiohttp import web
    from aiortc import RTCPeerConnection, RTCConfiguration, RTCSessionDescription
    from aiortc.rtcrtpsender import RTCRtpSender
    from aiortc.mediastreams import MediaStreamError, MediaStreamTrack
    from av import AudioFrame, VideoFrame
    import registry
    from tts.base_tts import BaseTTS
    from utils.logger import logger

    # Upstream info logs include narration text. Never persist them in this runtime.
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    logger.addHandler(logging.NullHandler())
    logger.setLevel(logging.CRITICAL)
    torch.set_num_threads(2)
    if not torch.cuda.is_available():
        raise RuntimeError("Isolated CUDA runtime is not available")

    class OfflineTTS(BaseTTS):
        def txt_to_audio(self, message):
            # MuseReal's constructor requires a registered TTS implementation.
            # Its upstream producer/render loops are deliberately never started:
            # LocalPlayer below owns offline synthesis and sample-indexed media.
            raise RuntimeError("Use the private sample-indexed media pipeline")

    # Existing BaseAvatar has a closed name->module map; register the offline
    # implementation through its supported slot without importing cloud EdgeTTS.
    sys.modules["tts.edge"] = types.ModuleType("tts.edge")
    registry.register("tts", "edgetts")(OfflineTTS)
    import avatars.musetalk_avatar as muse
    from avatars.musetalk.models.vae import VAE
    from avatars.musetalk.models.unet import PositionalEncoding
    from diffusers import UNet2DConditionModel

    def efficient_models():
        # mmap + meta avoids two 3.4GB host copies on this 16GB laptop.
        configuration = json.loads(Path("models/musetalkV15/musetalk.json").read_text())
        with torch.device("meta"):
            network = UNet2DConditionModel(**configuration)
        weights = torch.load("models/musetalkV15/unet.pth", mmap=True,
                             map_location="cpu", weights_only=True)
        network.load_state_dict(weights, assign=True)
        network = network.to(device="cuda", dtype=torch.float16).eval()
        vae = VAE(model_path="models/sd-vae", use_float16=True)
        return vae, SimpleNamespace(model=network, device=torch.device("cuda")), PositionalEncoding(384)

    muse.load_all_model = efficient_models
    print("Loading verified local MuseTalk model...", flush=True)
    model = muse.load_model()
    avatar = muse.load_avatar(profile["profile_id"])
    avatar_count = profile["frame_count"]
    loop_start, loop_end = motion_range(avatar_info, avatar_count)
    try:
        motion_library = load_motion_manifest(root, profile)
    except (ValueError, OSError):
        # Bad/missing gesture assets must not make text teaching unavailable or
        # restore unreviewed body loops. Never log paths or private metadata.
        motion_library = empty_motion_descriptor(profile)
        print("Reviewed motion library unavailable; using a stable body pose.", flush=True)
    public_motion = {"available": list(motion_library["available"]), "fallback": "stable-pose"}
    if any(len(part) != avatar_count for part in avatar):
        raise RuntimeError("Prepared avatar frame/latent counts disagree")
    if any(frame is None or frame.shape[:2] != (profile["height"], profile["width"]) for frame in avatar[0]):
        raise RuntimeError("Prepared avatar geometry disagrees")
    alpha_frames = []
    alpha_stabilization = {"applied": False}
    if profile["layout"] == "rgb-alpha-side-by-side-v1":
        for index in range(avatar_count):
            path = avatar_directory / "alpha" / f"{index:08d}.png"
            matte = cv2.imdecode(np.frombuffer(path.read_bytes(), dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
            if matte is None or matte.shape != (profile["height"], profile["width"]):
                raise RuntimeError("Prepared dynamic alpha is invalid")
            alpha_frames.append(matte)
        # Independent frame segmentation can briefly expose static wall pixels
        # around sleeves. Correct those outliers once on CPU, only where both
        # adjacent recorded RGB frames are nearly unchanged. Moving hands keep
        # their own contour, source RGB/alpha PNGs remain completely untouched.
        alpha_frames, alpha_stabilization = stabilize_alpha_frames(avatar[0], alpha_frames)
    avatar, alpha_frames, body_cache = compact_stable_pose_cache(
        avatar, alpha_frames, loop_start, public_motion["available"])
    personal_voice = None
    if profile["voice"] == "personal-gpt-sovits":
        from personal_voice import PersonalVoice
        personal_voice = PersonalVoice(root)
    avatar = (*avatar[:4], [latent.to(device="cuda", dtype=torch.float16) for latent in avatar[4]])
    before = time.perf_counter()
    muse.warm_up(RENDER_BATCH_SIZE, model)
    torch.cuda.synchronize()
    print(f"CUDA warmup complete ({time.perf_counter() - before:.2f}s); not a sustained FPS benchmark.", flush=True)
    if personal_voice:
        personal_voice.prepare()
        # Warm the actual voice pipeline with a fixed synthetic phrase, not a
        # student's text. No audio is played or retained, and readiness waits.
        personal_voice.synthesize("我们先看题目，再按步骤计算。", root / "cache/tts")
        print("Verified local personal voice initialized; perceptual similarity still requires listening.", flush=True)
    sessions = {}
    offer_lock = asyncio.Lock()
    worker_state = {"fault": False, "closing": False}

    def drain(buffer):
        with buffer.mutex:
            buffer.queue.clear()
            buffer.not_full.notify_all()

    class LocalPlayer:
        """Independent PCM delivery + genuinely rendered source-indexed video.

        Unlike upstream HumanPlayer, no audio passes through a GPU/render queue.
        One worker extracts Whisper features once per <=30 s context block,
        then renders bounded batches while continuous tracks own their clocks.
        """

        def __init__(self, instance, playback):
            self.instance, self.playback = instance, playback
            self.clock = RealtimeClock()
            self.media = SynchronizedMedia(playback)
            self.jobs = queue.Queue(maxsize=2)  # One actual job + one optional next PCM.
            self.prepared = PreparedSpeechSlot(playback)
            self.quit = threading.Event()
            self.worker = threading.Thread(target=self.render, name="local-sample-media", daemon=True)
            self.render_avatar = avatar
            self.render_alpha = alpha_frames
            self.motion_plan = plan_motion("neutral", neutral_frame=loop_start)
            self.external_asset = None  # At most one additional CPU cache.
            self.last_gesture = None
            self.last_gesture_time = -float("inf")
            self.idle_frame = instance.frame_list_cycle[loop_start].copy()
            self.watermark(self.idle_frame)
            self.idle_frame = self.pack_frame(self.idle_frame, loop_start)
            self.motion_cursor = loop_start
            self.motion_base = loop_start
            self.motion_identity = None
            self.last_delivered_source = -1
            self.audio = LocalTrack(self, "audio")
            self.video = LocalTrack(self, "video")
            self.worker.start()

        @staticmethod
        def watermark(frame):
            # Preserve upstream attribution, including on genuine idle frames.
            cv2.putText(frame, "LiveTalking", (10, 20), cv2.FONT_HERSHEY_SIMPLEX,
                        .3, (128, 128, 128), 1)

        def pack_frame(self, frame, index):
            if not self.render_alpha:
                return frame
            # H264/VP8 carry colour + this exact frame's actual person matte.
            # Alpha never relies on a frozen photo contour for moving hands.
            return np.concatenate((frame, cv2.cvtColor(self.render_alpha[index], cv2.COLOR_GRAY2BGR)), axis=1)

        def activate_motion(self, cue, metadata=None):
            now = time.monotonic()
            plan = plan_motion(cue, motion_library, neutral_frame=loop_start)
            # A gesture is an emphasis, not an endlessly repeated animation.
            if plan["recorded"] and cue == self.last_gesture and now - self.last_gesture_time < 12:
                plan = plan_motion("neutral", neutral_frame=loop_start)
            if plan["asset_id"] == "profile":
                selected, matte = avatar, alpha_frames
            else:
                try:
                    if not self.external_asset or self.external_asset[0] != plan["asset_id"]:
                        # Drop the old external cache before loading another;
                        # primary avatar remains available for safe fallback.
                        self.external_asset = None
                        self.render_avatar, self.render_alpha = avatar, alpha_frames
                        (self.instance.frame_list_cycle, self.instance.mask_list_cycle,
                         self.instance.coord_list_cycle, self.instance.mask_coords_list_cycle,
                         self.instance.input_latent_list_cycle) = avatar
                        loaded = load_motion_cache(motion_library, plan["asset_id"])
                        self.external_asset = (plan["asset_id"], loaded)
                    loaded = self.external_asset[1]
                    selected, matte = loaded[:5], loaded[5]
                except (ValueError, OSError):
                    plan = plan_motion("neutral", neutral_frame=loop_start)
                    selected, matte = avatar, alpha_frames
                    self.external_asset = None
            self.motion_plan = plan
            self.render_avatar, self.render_alpha = selected, matte
            (self.instance.frame_list_cycle, self.instance.mask_list_cycle,
             self.instance.coord_list_cycle, self.instance.mask_coords_list_cycle,
             self.instance.input_latent_list_cycle) = selected
            # Loading a CPU cache may outlast an interruption. A cancelled
            # utterance must not consume a future real gesture's cooldown.
            with self.playback.lock:
                if plan["recorded"] and (metadata is None or self.current(metadata)):
                    self.last_gesture, self.last_gesture_time = cue, now

        def submit(self, text, metadata):
            with self.playback.lock:
                if not self.playback.current(metadata):
                    return
                self.prepared.retain_for(text, self.identity(metadata))
                try:
                    self.jobs.put_nowait(("speak", text, dict(metadata)))
                except queue.Full:
                    self.playback.notify({**metadata, "status": "error"})
                    raise ValueError("Speech queue is occupied")

        @staticmethod
        def identity(metadata):
            return {key: metadata[key] for key in ("generation", "utterance_id")}

        def prepare_next(self, text, metadata):
            # This is not another utterance accepted by Playback. It cannot
            # reset current media, notify start/end or reveal future captions.
            with self.playback.lock:
                added, token = self.prepared.reserve(text, self.identity(metadata))
                if added:
                    try:
                        self.jobs.put_nowait(("prepare", text, token))
                    except queue.Full:
                        self.prepared.fail(token)
                        raise ValueError("Next speech queue is occupied")
                return not added

        def flush(self):
            drain(self.jobs)
            self.prepared.clear()
            self.media.cancel()

        def request_stop(self):
            self.quit.set()
            self.flush()
            self.audio.stop()
            self.video.stop()

        def join(self):
            self.worker.join(7)
            if self.worker.is_alive():
                raise RuntimeError("Local rendering did not stop within its bounded cleanup")
            self.external_asset = None
            self.render_avatar, self.render_alpha = avatar, alpha_frames
            (self.instance.frame_list_cycle, self.instance.mask_list_cycle,
             self.instance.coord_list_cycle, self.instance.mask_coords_list_cycle,
             self.instance.input_latent_list_cycle) = avatar

        def current(self, metadata):
            with self.playback.lock:
                return not self.quit.is_set() and self.playback.current(metadata)

        def infer_sources(self, source_indices, chunks):
            # Same pinned MuseTalk UNet/VAE operations, but latent indices must
            # match the *chosen PCM timestamps*, not a consecutive frame count.
            # This also keeps a future dynamic base avatar correctly indexed.
            instance = self.instance
            features = torch.from_numpy(np.stack(chunks)).to(
                device=instance.unet.device, dtype=instance.unet.model.dtype)
            features = instance.pe(features)
            latents = torch.cat([instance.input_latent_list_cycle[
                motion_frame_index(self.motion_plan, source)]
                for source in source_indices], dim=0).to(device=instance.unet.device,
                                                        dtype=instance.unet.model.dtype)
            prediction = instance.unet.model(latents, instance.timesteps,
                                            encoder_hidden_states=features).sample
            return instance.vae.decode_latents(prediction)

        @torch.inference_mode()
        def render(self):
            while not self.quit.is_set():
                try:
                    kind, text, metadata = self.jobs.get(timeout=.1)
                except queue.Empty:
                    continue
                audio = features = predicted = frames = chunks = frame = boundaries = cached = None
                try:
                    if kind == "prepare":
                        # Reached only after the preceding render job finishes:
                        # GPT-SoVITS does not compete with current lip inference.
                        if self.quit.is_set() or self.prepared.begin(metadata) is None:
                            continue
                        speech = personal_voice.synthesize if personal_voice else synthesize
                        audio, boundaries = speech(text, root / "cache/tts",
                            lambda: not self.quit.is_set() and self.prepared.current(metadata),
                            with_boundaries=True)
                        if audio.ndim != 1 or not audio.size or not np.isfinite(audio).all():
                            raise ValueError("Invalid prepared PCM")
                        self.prepared.complete(metadata, audio, boundaries)
                        continue
                    if not self.current(metadata):
                        continue
                    speech = personal_voice.synthesize if personal_voice else synthesize
                    cached = self.prepared.take(text, self.identity(metadata))
                    if cached is not None:
                        audio, boundaries = cached
                    else:
                        audio, boundaries = speech(text, root / "cache/tts", lambda: self.current(metadata),
                                                   with_boundaries=True)
                    if not self.current(metadata):
                        continue
                    if (audio.ndim != 1 or audio.size == 0 or not np.isfinite(audio).all()):
                        raise ValueError("Invalid offline speech PCM")
                    audio = np.pad(audio, (6400, 3200))  # 400 ms lead / 200 ms tail.
                    audio = np.pad(audio, (0, (-audio.size) % AUDIO_SAMPLES))
                    # SAPI positions measure genuine synthesized PCM. Include
                    # the unchanged 400 ms lead when comparing receiver clocks.
                    metadata={**metadata,"speech_boundaries":[{**boundary,
                        "audio_offset_ms":boundary["audio_offset_ms"]+400} for boundary in boundaries]}
                    if not self.media.prepare(audio, metadata):
                        continue
                    self.activate_motion(metadata.get("gesture", "neutral"), metadata)
                    with self.playback.lock:
                        if not self.current(metadata):
                            continue
                        self.motion_base = self.motion_cursor
                        self.motion_identity = (metadata["generation"], metadata["utterance_id"])
                        self.last_delivered_source = -1
                    source_indices = model_source_indices(audio.size)
                    for begin, end, context_begin, context_end in feature_windows(audio.size):
                        if not self.media.current(metadata) or not self.current(metadata):
                            break
                        before = time.perf_counter()
                        features = self.instance.audio_processor.audio2feat(audio[context_begin:context_end])
                        self.media.add_feature_time(time.perf_counter() - before, metadata)
                        first = bisect_left(source_indices, begin // VIDEO_SAMPLES)
                        last = bisect_left(source_indices, (end + VIDEO_SAMPLES - 1) // VIDEO_SAMPLES)
                        for offset_begin in range(first, last, RENDER_BATCH_SIZE):
                            if not self.media.current(metadata) or not self.current(metadata):
                                break
                            selected = source_indices[offset_begin:min(last, offset_begin + RENDER_BATCH_SIZE)]
                            count = len(selected)
                            padded = selected + [selected[-1]] * (RENDER_BATCH_SIZE - count)
                            chunks = [features[feature_indices(source, context_begin,
                                              len(features))].reshape(-1, 384) for source in padded]
                            before = time.perf_counter()
                            predicted = self.infer_sources(padded, chunks)
                            frames = []
                            for offset in range(count):
                                index = motion_frame_index(self.motion_plan, selected[offset])
                                frame = self.instance.paste_back_frame(predicted[offset], index)
                                self.watermark(frame)
                                frames.append(self.pack_frame(frame, index))
                            self.media.add_render_time(time.perf_counter() - before, metadata)
                            for offset, frame in enumerate(frames):
                                if not self.media.publish(selected[offset], frame, metadata):
                                    break
                            del predicted, frames, chunks
                        del features
                    self.media.finish_render(metadata)
                except Exception:
                    # Never log narration, COM payloads, image pixels or raw
                    # service error bodies. This identity is still fenced.
                    if kind == "prepare":
                        self.prepared.fail(metadata)  # Optional preparation is non-fatal.
                    else:
                        self.media.fail(metadata)
                finally:
                    # A cancelled/finished worker must not retain a previous
                    # utterance's PCM/features in its thread-local variables.
                    audio = features = predicted = frames = chunks = frame = boundaries = cached = None

    class LocalTrack(MediaStreamTrack):
        def __init__(self, player, kind):
            super().__init__()
            self.kind, self.player = kind, player

        async def recv(self):
            if self.readyState != "live" or self.player.playback.closed:
                raise MediaStreamError
            tick, delay, pts, base = self.player.clock.reserve(self.kind)
            if delay:
                await asyncio.sleep(delay)
            # There is no await after this lock: an old utterance can never be
            # reassigned a new generation while a queued recv waits for pacing.
            with self.player.playback.lock:
                if self.readyState != "live" or self.player.playback.closed:
                    raise MediaStreamError
                if self.kind == "audio":
                    samples, event = self.player.media.audio(tick)
                    frame = AudioFrame(format="s16", layout="mono", samples=AUDIO_SAMPLES)
                    pcm = (np.clip(samples, -1, 1) * 32767).astype(np.int16) if samples is not None else None
                    frame.planes[0].update(pcm.tobytes() if pcm is not None else bytes(AUDIO_SAMPLES * 2))
                    frame.sample_rate = SAMPLE_RATE
                    if event is not None:
                        self.player.playback.notify(event)
                else:
                    pixels = self.player.media.video(tick)
                    if pixels is None:
                        pixels = self.player.idle_frame
                    elif self.player.media.last_video_index != self.player.last_delivered_source:
                        # Only presented frames advance the next utterance's
                        # recorded motion. Render-ahead/cancelled frames do not.
                        source = self.player.media.last_video_index
                        self.player.last_delivered_source = source
                        self.player.motion_cursor = motion_frame_index(self.player.motion_plan, source)
                        self.player.idle_frame = pixels
                    frame = VideoFrame.from_ndarray(pixels, format="bgr24")
                frame.pts, frame.time_base = pts, base
                return frame

    async def close(sid):
        item = sessions.pop(sid, None)
        if not item:
            return
        playback, _, player, pc = item
        worker_state["closing"] = True
        with playback.lock:
            playback.closed = True
            player.request_stop()
        try:
            await asyncio.wait_for(pc.close(), 8)
            await asyncio.wait_for(asyncio.to_thread(player.join), 8)
        except Exception:
            worker_state["fault"] = True
            print("Media worker cleanup exceeded timeout; runtime restart may be needed.", flush=True)
        finally:
            worker_state["closing"] = False

    def item(body):
        sid = body.get("sessionid")
        if not isinstance(sid, str) or sid not in sessions:
            raise web.HTTPNotFound(text="Session unavailable")
        return sessions[sid]

    @web.middleware
    async def private(request, handler):
        # Browser cannot directly issue state mutations or read the service.
        if request.remote not in {"127.0.0.1", "::1"} or request.headers.get("Origin"):
            raise web.HTTPForbidden(text="Use authenticated classroom API")
        try:
            return await handler(request)
        except (ValueError, KeyError, TypeError):
            raise web.HTTPBadRequest(text="Invalid local avatar request")

    async def health(request):
        result = {"ready": not any(worker_state.values()), "protocol": "c-edu-local-avatar-v1",
                  "provider": "musetalk", "local_only": True, "profile": profile,
                  "alpha_stabilization": alpha_stabilization,
                  "body_cache": body_cache,
                  "active_sessions": len(sessions),
                  "features": {"prepare_next_pcm": True, "semantic_motion": True},
                  "motion": public_motion}
        if worker_state["fault"]:
            result["reason_code"] = "restart_required"
        return web.json_response(result)

    async def offer(request):
        body = await request.json()
        if body.get("type") != "offer" or not isinstance(body.get("sdp"), str) or len(body["sdp"]) > 65536:
            raise web.HTTPBadRequest(text="Invalid SDP")
        async with offer_lock:
            if worker_state["fault"]:
                raise web.HTTPServiceUnavailable(text="Local media cleanup failed; restart required")
            if sessions or worker_state["closing"]:
                raise web.HTTPConflict(text="Single-user runtime is occupied")
            sid = uuid.uuid4().hex
            playback = Playback()
            opt = SimpleNamespace(sessionid=sid, fps=25, batch_size=RENDER_BATCH_SIZE, tts="edgetts",
                                  transport="webrtc", customopt=[], l=10, m=8, r=10)
            instance = await asyncio.to_thread(muse.MuseAvatar if hasattr(muse, "MuseAvatar") else
                                              registry._REGISTRY["avatar"]["musetalk"], opt, model, avatar)
            instance.playback = playback
            player = LocalPlayer(instance, playback)
            pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
            sessions[sid] = playback, instance, player, pc
            pc.addTrack(player.audio)
            pc.addTrack(player.video)
            codecs = RTCRtpSender.getCapabilities("video").codecs
            pc.getTransceivers()[1].setCodecPreferences([c for c in codecs if c.name in {"H264", "VP8", "rtx"}])
            @pc.on("connectionstatechange")
            async def changed():
                if pc.connectionState in {"failed", "closed"}:
                    await close(sid)
            try:
                await pc.setRemoteDescription(RTCSessionDescription(body["sdp"], "offer"))
                await pc.setLocalDescription(await pc.createAnswer())
                # A cancelled signalling request or unused answer cannot reserve the GPU forever.
                async def no_connection():
                    await asyncio.sleep(20)
                    if sid in sessions and pc.connectionState != "connected":
                        await close(sid)
                asyncio.create_task(no_connection())
                return web.json_response({"sdp": pc.localDescription.sdp, "type": "answer", "sessionid": sid,
                                          "profile": profile,
                                          "features": {"prepare_next_pcm": True, "semantic_motion": True},
                                          "motion": public_motion})
            except BaseException:
                await close(sid)
                raise

    async def speak(request):
        body = await request.json()
        playback, _, player, _ = item(body)
        text = body.get("text")
        cue = body.get("gesture", "neutral")
        if (not isinstance(text, str) or not text.strip() or len(text) > 4000
                or type(cue) is not str or cue not in CUES):
            raise ValueError("Invalid speech")
        playback.accept(body.get("generation"), body.get("utterance_id"))
        player.submit(text, {"generation": playback.generation, "utterance_id": playback.utterance_id,
                             "gesture": cue})
        return web.json_response({"ok": True})

    async def prepare_next(request):
        body = await request.json()
        _, _, player, _ = item(body)
        text = body.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > 4000:
            raise ValueError("Invalid next speech")
        duplicate = player.prepare_next(text, {"generation": body.get("generation"),
                                              "utterance_id": body.get("utterance_id")})
        return web.json_response({"ok": True, "duplicate": duplicate})

    async def interrupt(request):
        body = await request.json()
        playback, _, player, _ = item(body)
        with playback.lock:
            if playback.interrupt(body.get("generation")):
                player.flush()
        return web.json_response({"ok": True})

    async def status(request):
        playback, _, player, _ = item(await request.json())
        return web.json_response({**playback.snapshot(), "pipeline_diagnostics": {
            **player.media.snapshot(), **player.clock.snapshot(),
            "next_pcm": player.prepared.snapshot(),
            "body_motion_mode": player.motion_plan["mode"],
            "body_motion_cue": player.motion_plan["cue"],
            "target_model_frame_rate": MODEL_FRAME_RATE, "transport_video_frame_rate": 25}})

    async def stop(request):
        body = await request.json()
        await close(body.get("sessionid"))
        return web.json_response({"ok": True})

    async def watchdog(app):
        async def sweep():
            while True:
                await asyncio.sleep(10)
                for sid, (p, _, _, _) in list(sessions.items()):
                    if time.monotonic() - p.touched > 120 or time.monotonic() - p.created > 1800:
                        await close(sid)
        task = asyncio.create_task(sweep())
        yield
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        for sid in list(sessions):
            await close(sid)
        if personal_voice:
            await asyncio.to_thread(personal_voice.close)

    app = web.Application(middlewares=[private], client_max_size=128 * 1024)
    app.cleanup_ctx.append(watchdog)
    app.router.add_get("/local/health", health)
    for path, handler in [("/offer", offer), ("/local/speak", speak), ("/local/prepare", prepare_next),
                          ("/local/interrupt", interrupt), ("/local/status", status), ("/local/close", stop)]:
        app.router.add_post(path, handler)
    print(f"Local-only avatar ready at 127.0.0.1:8010 ({profile['profile_id']}, {profile['voice']}).", flush=True)
    web.run_app(app, host="127.0.0.1", port=8010, access_log=None)


if __name__ == "__main__":
    main()
