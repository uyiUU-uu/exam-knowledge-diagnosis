"""Authenticated lesson bindings for the isolated, loopback-only avatar worker.

The worker owns GPU rendering and local TTS. This bridge sends already prepared
speech, never calls an LLM, accepts a provider URL or forwards its error body.
Bindings are intentionally ephemeral: one local workstation, one active avatar.
"""
import asyncio
import json
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import httpx


BASE_URL = "http://127.0.0.1:8010"
PROTOCOL = "c-edu-local-avatar-v1"
MAX_RESPONSE_BYTES = 131072
MAX_TEXT_CHARS = 4000
IDLE_TIMEOUT = 120
MAX_SESSION_SECONDS = 1800
SETUP_STATUS_PATH = Path("D:/数字人/setup-status.json")
MAX_SETUP_STATUS_BYTES = 4096
_SETUP_HINTS = {
    "cuda-download": "本地数字人尚未就绪：自动安装流程已启动，正在下载 CUDA 运行组件，请等待下载完成。",
    "model-download-and-verification": "本地数字人尚未就绪：自动安装流程已启动，正在下载并校验数字人模型，请等待下载完成。",
    "media-dependencies": "本地数字人尚未就绪：自动安装流程正在准备音视频与推理组件，请稍后重试。",
    "prepare-own-avatar": "本地数字人尚未就绪：正在本机准备你的照片形象，尚未开始实时音视频验收。",
    "failed": "本地数字人安装尚未完成，请检查本地安装日志并继续安装，再重新连接。",
}
_ID = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
_STATUSES = {"idle", "preparing", "speaking", "ended", "interrupted", "error"}
GESTURES = {"neutral", "explain", "question", "enumerate", "emphasize", "point_left", "compare", "summary", "listen"}


def public_features(value):
    if value is None:
        return None
    if not isinstance(value, dict) or any(type(value[key]) is not bool
            for key in ("prepare_next_pcm", "semantic_motion") if key in value):
        raise AvatarError(502, "本地数字人的能力配置异常，请重新启动数字人服务。")
    return {key: value[key] for key in ("prepare_next_pcm", "semantic_motion") if key in value}


def public_motion(value):
    if value is None:
        return None
    if (not isinstance(value, dict) or not isinstance(value.get("available"), list)
            or len(value["available"]) > len(GESTURES)
            or any(type(cue) is not str or cue not in GESTURES for cue in value["available"])
            or len(set(value["available"])) != len(value["available"])
            or value.get("fallback") != "stable-pose"):
        raise AvatarError(502, "本地数字人的动作配置异常，请重新启动数字人服务。")
    return {"available": list(value["available"]), "fallback": "stable-pose"}


def public_profile(value):
    """Validate only public geometry; worker paths/secrets never reach the UI."""
    if value is None:
        return None  # Older photo workers retain the existing contract.
    if (not isinstance(value, dict) or type(value.get("profile_id")) is not str
            or type(value.get("voice")) is not str or type(value.get("layout")) is not str
            or value.get("profile_id") not in {"teacher_photo_v1", "teacher_video_v1"}
            or value.get("voice") not in {"windows", "personal-gpt-sovits"}
            or value.get("layout") not in {"rgb-video-v1", "rgb-alpha-side-by-side-v1"}
            or type(value.get("width")) is not int or not 240 <= value["width"] <= 720
            or type(value.get("height")) is not int or not 320 <= value["height"] <= 960
            or value["width"] % 2 or value["height"] % 2
            or type(value.get("frame_count")) is not int or not 1 <= value["frame_count"] <= 300
            or type(value.get("source_fps")) is not int or value["source_fps"] != 25
            or (value["profile_id"] == "teacher_video_v1") != (value["layout"] == "rgb-alpha-side-by-side-v1")
            or value["profile_id"] == "teacher_video_v1" and value["frame_count"] < 2
            or value["profile_id"] == "teacher_photo_v1" and value["frame_count"] != 1):
        raise AvatarError(502, "本地数字人的形象配置异常，请重新启动数字人服务。")
    return {key: value[key] for key in ("profile_id", "voice", "layout", "width", "height", "frame_count", "source_fps")}


def _setup_hint():
    """Read a bounded fixed local marker, expose only enumerated public text.

    A setup marker is never health evidence: it can explain an unavailable
    worker, but cannot enable readiness, infer acceptance or expose diagnostics.
    """
    try:
        with SETUP_STATUS_PATH.open("rb") as source:
            content = source.read(MAX_SETUP_STATUS_BYTES + 1)
        if len(content) > MAX_SETUP_STATUS_BYTES:
            return None
        status = json.loads(content)
        if not isinstance(status, dict) or not isinstance(status.get("stage"), str):
            return None
        return _SETUP_HINTS.get(status["stage"])
    except (OSError, ValueError, UnicodeError, RecursionError):
        return None


class AvatarError(Exception):
    """A fixed public message; upstream diagnostics must stay inside the worker."""

    def __init__(self, status=503, message="本地数字人服务尚未就绪，请先启动数字人服务。"):
        self.status = status
        self.message = message
        super().__init__(message)


@dataclass
class Binding:
    id: str
    owner: str
    tutor_session_id: str
    created: float
    touched: float
    remote_id: str = ""
    generation: int = 0
    interrupt_confirmed: bool = False
    utterances: dict = field(default_factory=dict)
    controls: dict = field(default_factory=dict)
    features: dict = field(default_factory=dict)
    motion: dict = field(default_factory=dict)
    watcher: object = None
    closed: bool = False


class LocalAvatarBridge:
    def __init__(self, clock=time.monotonic, client_factory=httpx.AsyncClient):
        self.clock = clock
        self.client_factory = client_factory
        self.bindings = {}
        self.lock = threading.RLock()

    async def _request(self, path, payload=None, *, timeout=8, method="POST"):
        # Paths are selected by this module, never by the client or configuration.
        if path not in {"/local/health", "/offer", "/local/speak", "/local/prepare", "/local/interrupt",
                        "/local/status", "/local/close"}:
            raise AvatarError(500, "数字人连接参数无效。")
        try:
            async with asyncio.timeout(timeout):
                async with self.client_factory(trust_env=False, follow_redirects=False,
                                               timeout=httpx.Timeout(timeout, connect=3)) as client:
                    async with client.stream(method, BASE_URL + path, json=payload,
                                             headers={"Accept": "application/json"}) as response:
                        if response.status_code != 200:
                            raise AvatarError()
                        if "application/json" not in response.headers.get("content-type", "").lower():
                            raise AvatarError(502, "本地数字人服务协议不匹配，请检查启动版本。")
                        body = bytearray()
                        async for chunk in response.aiter_bytes():
                            body.extend(chunk)
                            if len(body) > MAX_RESPONSE_BYTES:
                                raise AvatarError(502, "本地数字人服务返回数据异常。")
                        result = json.loads(body)
                        if not isinstance(result, dict):
                            raise AvatarError(502, "本地数字人服务返回数据异常。")
                        return result
        except AvatarError:
            raise
        except (httpx.HTTPError, TimeoutError, ValueError, UnicodeError):
            raise AvatarError() from None

    async def capabilities(self):
        await self.prune()
        result = {"ready": False, "provider": "musetalk", "local_only": True,
                  "max_sessions": 1, "idle_timeout_seconds": IDLE_TIMEOUT,
                  "max_session_seconds": MAX_SESSION_SECONDS}
        try:
            health = await self._request("/local/health", method="GET", timeout=3)
            if (health.get("protocol") != PROTOCOL or health.get("provider") != "musetalk"
                    or health.get("local_only") is not True or not isinstance(health.get("ready"), bool)):
                raise AvatarError(502, "本地数字人服务协议不匹配，请检查启动版本。")
            descriptor = public_profile(health.get("profile"))
            features = public_features(health.get("features"))
            motion = public_motion(health.get("motion"))
            result["ready"] = health["ready"]
            if descriptor is not None:
                result["profile"] = descriptor
            if features is not None:
                result["features"] = features
            if motion is not None:
                result["motion"] = motion
            if not result["ready"]:
                result["reason"] = ("本地数字人上次会话清理未完成，请停止并重新启动数字人服务；文字讲解仍可使用。"
                                    if health.get("reason_code") == "restart_required" else
                                    "本地数字人正在准备模型或形象，请稍后重试。")
        except AvatarError as error:
            # A responding worker's protocol error is more authoritative than
            # a possibly stale installation file. Only unavailable health gets
            # the optional setup explanation, always with ready remaining false.
            result["reason"] = (_setup_hint() if error.status == 503 else None) or error.message
        return result

    def lookup(self, binding_id):
        if not isinstance(binding_id, str) or not re.fullmatch(r"[a-f0-9]{32}", binding_id):
            raise AvatarError(404, "数字人课堂连接不存在或已结束。")
        with self.lock:
            binding = self.bindings.get(binding_id)
            if not binding or binding.closed:
                raise AvatarError(404, "数字人课堂连接不存在或已结束。")
            return binding

    def _expired(self, binding):
        now = self.clock()
        return now - binding.touched >= IDLE_TIMEOUT or now - binding.created >= MAX_SESSION_SECONDS

    async def touch(self, binding):
        if self._expired(binding):
            await self.close(binding)
            raise AvatarError(410, "数字人课堂连接已超时，请重新连接。")
        with self.lock:
            if binding.closed:
                raise AvatarError(404, "数字人课堂连接不存在或已结束。")
            binding.touched = self.clock()

    async def prune(self):
        with self.lock:
            expired = [binding for binding in self.bindings.values() if self._expired(binding)]
        for binding in expired:
            await self.close(binding)

    async def _watch_expiry(self, binding):
        try:
            while not binding.closed:
                delay = min(binding.touched + IDLE_TIMEOUT, binding.created + MAX_SESSION_SECONDS) - self.clock()
                await asyncio.sleep(max(.05, delay))
                if self._expired(binding):
                    await self.close(binding)
        except asyncio.CancelledError:
            pass

    async def connect(self, owner, tutor_session_id, sdp):
        await self.prune()
        health = await self.capabilities()
        if not health["ready"]:
            raise AvatarError(503, health["reason"])
        with self.lock:
            if self.bindings:
                raise AvatarError(409, "本机同时仅支持一个数字人课堂，请先结束已连接的课堂。")
            now = self.clock()
            binding = Binding(uuid.uuid4().hex, str(owner), tutor_session_id, now, now)
            self.bindings[binding.id] = binding
        try:
            answer = await self._request("/offer", {"sdp": sdp, "type": "offer"}, timeout=45)
            remote_id = answer.get("sessionid")
            if isinstance(remote_id, str) and _ID.fullmatch(remote_id):
                binding.remote_id = remote_id
            if (not binding.remote_id or answer.get("type") != "answer"
                    or not isinstance(answer.get("sdp"), str)
                    or not answer["sdp"].startswith("v=0") or len(answer["sdp"]) > 65536):
                raise AvatarError(502, "本地数字人未返回有效的视频连接。")
            binding.watcher = asyncio.create_task(self._watch_expiry(binding))
            descriptor = public_profile(answer.get("profile"))
            features = public_features(answer.get("features"))
            motion = public_motion(answer.get("motion"))
            if descriptor != health.get("profile"):
                raise AvatarError(502, "数字人形象在连接过程中发生变化，请重新连接。")
            if features != health.get("features") or motion != health.get("motion"):
                raise AvatarError(502, "数字人能力在连接过程中发生变化，请重新连接。")
            binding.features = features or {}
            binding.motion = motion or {}
            return {"avatar_session_id": binding.id, "sdp": answer["sdp"],
                    "type": "answer", "generation": 0,
                    **({"profile": descriptor} if descriptor is not None else {}),
                    **({"features": features} if features is not None else {}),
                    **({"motion": motion} if motion is not None else {})}
        except BaseException:
            await self.close(binding)
            raise

    async def _speech_control(self, action, binding, text, utterance_id, generation, gesture=None):
        await self.touch(binding)
        with self.lock:
            if generation != binding.generation:
                raise AvatarError(409, "这段讲解已被打断，请使用当前课堂状态重新播放。")
            key = (generation, utterance_id)
            previous = binding.utterances.get(key)
            if previous is not None:
                if previous != text:
                    raise AvatarError(409, "同一播报编号不能对应不同的讲解。")
            elif len(binding.utterances) >= 200:
                raise AvatarError(409, "本轮播报已达到上限，请重新连接课堂。")
            binding.utterances[key] = text
            # Prepare and speak share the immutable text identity but have
            # separate acknowledgements. Preparing must never count as speech.
            operation_key = (action, generation, utterance_id)
            previous_control = binding.controls.get(operation_key)
            if previous_control is True:
                return {"ok": True, "duplicate": True, "generation": generation}
            if previous_control is not None:
                raise AvatarError(409, "这段讲解正在处理，请稍后使用同一编号重试。")
            if action == "prepare" and not binding.features.get("prepare_next_pcm"):
                return {"ok": False, "supported": False, "generation": generation}
            token = object()
            binding.controls[operation_key] = token
        try:
            payload = {"sessionid": binding.remote_id, "text": text,
                       "utterance_id": utterance_id, "generation": generation}
            if (action == "speak" and binding.features.get("semantic_motion")
                    and gesture in binding.motion.get("available", [])):
                payload["gesture"] = gesture
            result = await self._request("/local/" + action, payload)
            if result.get("ok") is not True:
                raise AvatarError(502, "本地数字人暂时无法播报，请重新连接课堂。")
            with self.lock:
                if binding.closed or generation != binding.generation:
                    raise AvatarError(409, "这段讲解已被打断。")
                if binding.controls.get(operation_key) is token:
                    binding.controls[operation_key] = True
            return {"ok": True, "generation": generation}
        except BaseException:
            with self.lock:
                # A timeout is ambiguous: the worker may have accepted it.
                # Retain the text reservation for safe retries; an old request
                # cannot erase a newer operation after interruption.
                if binding.controls.get(operation_key) is token:
                    binding.controls.pop(operation_key, None)
            raise

    async def prepare(self, binding, text, utterance_id, generation):
        return await self._speech_control("prepare", binding, text, utterance_id, generation)

    async def speak(self, binding, text, utterance_id, generation, gesture=None):
        return await self._speech_control("speak", binding, text, utterance_id, generation, gesture)

    async def interrupt(self, binding, generation):
        await self.touch(binding)
        with self.lock:
            if generation < binding.generation or generation == 0:
                raise AvatarError(409, "这次打断已过期，请使用当前课堂状态。")
            if generation == binding.generation and binding.interrupt_confirmed:
                return {"ok": True, "generation": generation, "duplicate": True}
            # Mark the new generation before I/O. In-flight old speak requests
            # must be rejected by both the bridge and the worker.
            if generation != binding.generation:
                binding.generation = generation
                binding.interrupt_confirmed = False
            binding.utterances.clear()
            binding.controls.clear()
        result = await self._request("/local/interrupt", {"sessionid": binding.remote_id,
                                                         "generation": generation})
        if result.get("ok") is not True:
            raise AvatarError(502, "数字人打断失败，请结束课堂后重新连接。")
        with self.lock:
            if generation != binding.generation or binding.closed:
                raise AvatarError(409, "这次打断已过期，请使用当前课堂状态。")
            binding.interrupt_confirmed = True
        return {"ok": True, "generation": generation}

    async def status(self, binding):
        await self.touch(binding)
        state = await self._request("/local/status", {"sessionid": binding.remote_id}, timeout=3)
        utterance_id = state.get("utterance_id") or None
        generation = state.get("generation")
        duration = state.get("duration_ms")
        event_seq = state.get("event_seq")
        boundaries = state.get("speech_boundaries", [])
        if (not isinstance(state.get("speaking"), bool) or type(generation) is not int or generation < 0
                or type(state.get("status")) is not str or state.get("status") not in _STATUSES
                or utterance_id is not None and (not isinstance(utterance_id, str) or not _ID.fullmatch(utterance_id))
                or type(duration) not in {int, float} or not 0 <= duration <= 1800000
                or type(event_seq) is not int or event_seq < 0):
            raise AvatarError(502, "本地数字人的播放状态异常，请重新连接课堂。")
        previous=-1
        if not isinstance(boundaries,list) or len(boundaries)>8000:
            raise AvatarError(502, "本地数字人的语音边界异常，请重新连接课堂。")
        for boundary in boundaries:
            if (not isinstance(boundary,dict) or type(boundary.get("name")) is not str
                    or boundary.get("name") not in {"word","sentence","sentence-end","phrase-start","phrase-end"}
                    or type(boundary.get("char_index")) is not int or not 0<=boundary["char_index"]<=8000
                    or type(boundary.get("length")) is not int
                    or not (boundary["length"] == 0 if boundary.get("name") in {"sentence-end","phrase-start","phrase-end"} else 0<boundary["length"]<=8000)
                    or boundary["char_index"]+boundary["length"]>8000
                    or boundary.get("name") == "phrase-start" and (type(boundary.get("char_end")) is not int
                        or not boundary["char_index"]<boundary["char_end"]<=8000)
                    or type(boundary.get("audio_offset_ms")) not in {int,float}
                    or not 0<=boundary["audio_offset_ms"]<=duration
                    or boundary["audio_offset_ms"]<previous):
                raise AvatarError(502, "本地数字人的语音边界异常，请重新连接课堂。")
            previous=boundary["audio_offset_ms"]
        if generation != binding.generation:
            # Do not let a late end event resume narration or reopen the mic.
            raise AvatarError(409, "数字人正在清理旧播报，请稍后重试。")
        return {"avatar_session_id": binding.id, "speaking": state["speaking"],
                "generation": generation, "utterance_id": utterance_id,
                "status": state["status"], "duration_ms": duration, "event_seq": event_seq,
                "speech_boundaries": [{**{key:boundary[key] for key in
                    ("name","char_index","length","audio_offset_ms")},
                    **({"char_end":boundary["char_end"]} if boundary["name"] == "phrase-start" else {})}
                    for boundary in boundaries]}

    async def close(self, binding):
        with self.lock:
            if binding.closed:
                return {"ok": True}
            binding.closed = True
            binding.utterances.clear()
            binding.controls.clear()
            self.bindings.pop(binding.id, None)
            watcher = binding.watcher
            if watcher and watcher is not asyncio.current_task():
                watcher.cancel()
        if binding.remote_id:
            try:
                await self._request("/local/close", {"sessionid": binding.remote_id}, timeout=3)
            except AvatarError:
                # Browser PeerConnection.close() and the worker's handshake
                # timeout provide the other cleanup paths if it is offline.
                pass
        return {"ok": True}


bridge = LocalAvatarBridge()
