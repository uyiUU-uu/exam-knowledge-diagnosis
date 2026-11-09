"""One bounded, ephemeral next-PCM slot. Never changes live playback state.

The same render worker prepares it only after finishing current mouth frames;
there is no second GPU producer, disk cache or cross-session sharing.
"""
from __future__ import annotations

import re
import time

ID = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
MAX_PREPARED_SAMPLES = 180 * 16000  # One float32 PCM is at most 11.52 MB in host RAM.


class PreparedSpeechSlot:
    def __init__(self, playback, *, now=time.monotonic, lifetime=90):
        self.playback, self.now = playback, now
        self.lifetime = lifetime
        self.entry = None
        self.ticket = 0
        self.hits = self.misses = self.discarded = 0

    def _valid(self, metadata):
        return (not self.playback.closed and type(metadata.get("generation")) is int
                and metadata["generation"] == self.playback.generation
                and isinstance(metadata.get("utterance_id"), str)
                and ID.fullmatch(metadata["utterance_id"]))

    def _expire(self):
        if self.entry and self.now() - self.entry["created"] >= self.lifetime:
            self.clear()

    def clear(self):
        with self.playback.lock:
            if self.entry:
                self.discarded += 1
            self.entry = None
            self.ticket += 1

    def reserve(self, text, metadata):
        with self.playback.lock:
            self._expire()
            if (not self._valid(metadata) or not isinstance(text, str)
                    or not text.strip() or len(text) > 4000 or "\0" in text):
                raise ValueError("Invalid next speech preparation")
            if self.entry:
                if self.entry["metadata"] == metadata and self.entry["text"] == text:
                    return False, dict(self.entry["token"])
                raise ValueError("Next speech slot is occupied")
            self.ticket += 1
            token = {**metadata, "ticket": self.ticket}
            self.entry = {"metadata": dict(metadata), "token": token, "text": text,
                          "created": self.now(), "state": "queued", "payload": None}
            return True, dict(token)

    def current(self, token):
        with self.playback.lock:
            self._expire()
            return bool(self.entry and self._valid(token) and self.entry["token"] == token)

    def begin(self, token):
        with self.playback.lock:
            if not self.current(token) or self.entry["state"] != "queued":
                return None
            self.entry["state"] = "preparing"
            return self.entry["text"]

    def complete(self, token, audio, boundaries):
        with self.playback.lock:
            if not self.current(token) or self.entry["state"] != "preparing":
                return False
            if not 1 <= len(audio) <= MAX_PREPARED_SAMPLES:
                self.clear()  # Long utterances fall back to the ordinary path.
                return False
            self.entry.update(state="ready", payload=(audio, [dict(x) for x in boundaries]))
            return True

    def fail(self, token):
        with self.playback.lock:
            if self.current(token):
                self.clear()

    def retain_for(self, text, metadata):
        """New actual speech may keep only its exactly matching preparation."""
        with self.playback.lock:
            self._expire()
            matches = bool(self.entry and self._valid(metadata)
                           and self.entry["metadata"] == metadata and self.entry["text"] == text)
            if not matches:
                self.clear()
            return matches

    def take(self, text, metadata):
        with self.playback.lock:
            self._expire()
            if (self.entry and self._valid(metadata) and self.entry["metadata"] == metadata
                    and self.entry["text"] == text and self.entry["state"] == "ready"):
                payload = self.entry["payload"]
                self.entry = None
                self.hits += 1
                return payload
            self.misses += 1
            return None

    def snapshot(self):
        with self.playback.lock:
            self._expire()
            return {"state": self.entry["state"] if self.entry else "empty",
                    "pcm_samples": len(self.entry["payload"][0])
                    if self.entry and self.entry["payload"] else 0,
                    "hits": self.hits, "misses": self.misses, "discarded": self.discarded}
