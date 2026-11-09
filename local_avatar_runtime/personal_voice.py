"""Cancellable local personal-voice adapter, isolated from avatar dependencies."""
from __future__ import annotations

import base64
import json
import math
import os
import queue
import subprocess
import threading
import time
import uuid
from pathlib import Path


class PersonalVoice:
    def __init__(self, root=Path("D:/数字人"), *, device="cuda", timeout=120):
        root = Path(root).resolve()
        self.root = root if root.name == "personal-voice" else root / "personal-voice"
        if device not in {"cuda", "cpu"} or not 10 <= timeout <= 300:
            raise ValueError("Invalid personal-voice runtime settings")
        self.device, self.timeout = device, timeout
        self.process, self.responses = None, None
        self.lock = threading.RLock()
        self.last_metrics = {}

    def configured(self):
        try:
            config = json.loads((self.root / "reference.json").read_text(encoding="utf-8"))
            if not isinstance(config, dict):
                return False
            audio_only = config.get("reference_mode") == "audio-only" and config.get("transcript") == ""
            reviewed = config.get("reference_mode") == "reviewed-text" and config.get("transcript_reviewed") is True
            return config.get("enabled") is True and (audio_only or reviewed)
        except (OSError, ValueError):
            return False

    def _write(self, value):
        if self.process is None or self.process.poll() is not None:
            raise RuntimeError("Personal voice worker is unavailable")
        self.process.stdin.write(json.dumps(value, ensure_ascii=True, separators=(",", ":")) + "\n")
        self.process.stdin.flush()

    def _launch(self, is_current):
        if self.process is not None and self.process.poll() is None:
            return
        if not self.configured():
            raise RuntimeError("Personal voice reference is not enabled and reviewed")
        python = self.root / "venv/Scripts/python.exe"
        helper = Path(__file__).resolve().with_name("personal_voice_worker.py")
        if not python.is_file():
            raise RuntimeError("Dedicated personal voice Python is missing")
        env = {key: value for key, value in os.environ.items()
               if key.upper() in {"SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP", "SYSTEMDRIVE", "USERPROFILE"}}
        env.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
                   PYTHONUTF8="1", HF_HOME=str(self.root / "cache/huggingface"))
        self.process = subprocess.Popen([str(python), "-I", str(helper), "--root", str(self.root), "--device", self.device],
                    cwd=str(self.root), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.responses = queue.Queue(maxsize=4)
        responses, process = self.responses, self.process
        def read():
            try:
                while True:
                    line = process.stdout.readline(16_000_001)
                    if not line:
                        break
                    if len(line) > 16_000_000 or not line.endswith("\n"):
                        raise ValueError("Oversized IPC response")
                    responses.put(json.loads(line), timeout=1)
            except Exception:
                pass
            finally:
                try:
                    responses.put_nowait({"type": "error", "code": "worker_closed"})
                except queue.Full:
                    pass
        threading.Thread(target=read, daemon=True).start()
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            if not is_current():
                self.close()
                raise RuntimeError("Personal voice preparation cancelled")
            try:
                result = responses.get(timeout=.05)
            except queue.Empty:
                continue
            if result.get("type") == "progress" and isinstance(result.get("stage"), str):
                stage = result["stage"]
                if len(stage) <= 64 and all(char in "abcdefghijklmnopqrstuvwxyz-" for char in stage):
                    self.last_metrics["initialization_stage"] = stage
                continue
            if result.get("type") != "ready":
                self.close()
                raise RuntimeError("Personal voice initialization failed (" + str(result.get("category", "unavailable")) + ")")
            self.last_metrics = {key: value for key, value in result.items() if key != "type"}
            return
        self.close()
        raise RuntimeError("Personal voice initialization timed out at " + self.last_metrics.get("initialization_stage", "process-start"))

    def prepare(self, is_current=lambda: True):
        with self.lock:
            self._launch(is_current)
            return dict(self.last_metrics)

    def synthesize(self, text, cache=None, is_current=lambda: True, *, with_boundaries=False):
        import numpy as np
        if not isinstance(text, str) or not text.strip() or len(text) > 4000 or "\x00" in text:
            raise ValueError("Invalid personal voice narration")
        with self.lock:
            self._launch(is_current)
            identifier = uuid.uuid4().hex
            self._write({"command": "synthesize", "id": identifier, "text": text})
            deadline = time.monotonic() + self.timeout
            cancelled = False
            while time.monotonic() < deadline:
                if not is_current() and not cancelled:
                    self._write({"command": "cancel", "id": identifier})
                    cancelled = True
                    deadline = min(deadline, time.monotonic() + 5)
                try:
                    result = self.responses.get(timeout=.04)
                except queue.Empty:
                    continue
                if result.get("id") != identifier:
                    if result.get("code") == "worker_closed":
                        self.close()
                        raise RuntimeError("Personal voice worker closed")
                    continue
                if cancelled or not is_current():
                    raise RuntimeError("Personal voice cancelled")
                if result.get("type") != "result":
                    raise RuntimeError("Personal voice synthesis failed (" + str(result.get("category", "unavailable")) + ")")
                if result.get("sample_rate") != 16000 or type(result.get("samples")) is not int or not 1 <= result["samples"] <= 2_880_000:
                    self.close()
                    raise RuntimeError("Invalid personal voice PCM metadata")
                payload = base64.b64decode(result["pcm_f32le"], validate=True)
                if len(payload) != result["samples"] * 4:
                    self.close()
                    raise RuntimeError("Invalid personal voice PCM byte length")
                audio = np.frombuffer(payload, dtype="<f4").astype(np.float32, copy=True)
                if not np.isfinite(audio).all() or np.max(np.abs(audio)) > 1.05:
                    self.close()
                    raise RuntimeError("Invalid personal voice PCM levels")
                boundaries = validate_boundaries(result.get("boundaries"), text, audio.size)
                self.last_metrics.update({key: result[key] for key in ("synthesis_seconds", "warnings_count", "warning_categories", "gpu_peak_mb") if key in result})
                self.last_metrics.update(samples=audio.size, duration_seconds=audio.size / 16000,
                                         sentence_boundaries=len(boundaries), local_only=True)
                return (audio, boundaries) if with_boundaries else audio
            self.close()
            raise RuntimeError("Personal voice cancelled or timed out")

    def close(self):
        with self.lock:
            process = self.process
            self.process, self.responses = None, None
            if process is None:
                return
            try:
                if process.poll() is None:
                    process.stdin.write('{"command":"close"}\n')
                    process.stdin.flush()
                    try:
                        process.wait(timeout=.5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=3)
            except (OSError, subprocess.SubprocessError):
                if process.poll() is None:
                    process.kill()
            finally:
                for stream in (process.stdin, process.stdout, process.stderr):
                    if stream is not None:
                        stream.close()


def validate_boundaries(boundaries, text, samples):
    if not isinstance(boundaries, list) or len(boundaries) > 8000:
        raise RuntimeError("Invalid personal voice sentence boundaries")
    if any(isinstance(item, dict) and item.get("name") in {"phrase-start", "phrase-end"} for item in boundaries):
        return validate_phrase_boundaries(boundaries, text, samples)
    source_length = len(text.encode("utf-16-le")) // 2
    previous_source, previous_time = -1, -1
    clean = []
    for item in boundaries:
        if not isinstance(item, dict):
            raise RuntimeError("Invalid personal voice sentence boundary")
        offset, position = item.get("audio_offset_ms"), item.get("char_index")
        if (item.get("name") != "sentence-end" or item.get("length") != 0
                or type(position) is not int or not previous_source < position <= source_length
                or type(offset) not in {int, float} or not math.isfinite(offset)
                or not previous_time < offset <= samples / 16):
            raise RuntimeError("Invalid personal voice sentence endpoint")
        clean.append({"name": "sentence-end", "char_index": position,
                      "length": 0, "audio_offset_ms": offset})
        previous_source, previous_time = position, offset
    if not clean or clean[-1]["char_index"] != source_length or abs(clean[-1]["audio_offset_ms"] - samples / 16) > .1:
        raise RuntimeError("Incomplete personal voice sentence endpoints")
    return clean


def validate_phrase_boundaries(boundaries, text, samples):
    """Validate paired clause spans and actual PCM times before exposing cues."""
    positions, position = {0}, 0
    for char in text:
        position += len(char.encode("utf-16-le")) // 2
        positions.add(position)
    duration = samples / 16
    source, previous_time, opened, clean = 0, -1, None, []
    for item in boundaries:
        if not isinstance(item, dict):
            raise RuntimeError("Invalid personal voice phrase boundary")
        name, offset, index = item.get("name"), item.get("audio_offset_ms"), item.get("char_index")
        if (type(index) is not int or index not in positions or type(item.get("length")) is not int or item["length"] != 0
                or type(offset) not in {int, float} or not math.isfinite(offset)
                or not 0 <= offset <= duration or offset < previous_time):
            raise RuntimeError("Invalid personal voice phrase position or time")
        entry = {"name": name, "char_index": index, "length": 0, "audio_offset_ms": offset}
        if name == "phrase-start":
            end = item.get("char_end")
            if opened is not None or index != source or type(end) is not int or end not in positions or end <= index:
                raise RuntimeError("Invalid personal voice phrase start")
            opened = (end, offset)
            entry["char_end"] = end
        elif name == "phrase-end":
            if opened is None or index != opened[0] or offset <= opened[1]:
                raise RuntimeError("Invalid personal voice phrase end")
            source, opened = index, None
        elif name == "sentence-end":
            if opened is not None or index != source or not source:
                raise RuntimeError("Invalid personal voice sentence end")
        else:
            raise RuntimeError("Invalid personal voice boundary kind")
        clean.append(entry)
        previous_time = offset
    if (not clean or opened is not None or source != position or clean[-1]["name"] != "sentence-end"
            or abs(clean[-1]["audio_offset_ms"] - duration) > .1):
        raise RuntimeError("Incomplete personal voice phrase boundaries")
    return clean
