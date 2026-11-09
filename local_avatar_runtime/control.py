"""Generation-aware media state; independent of CUDA and Windows COM for tests."""
from __future__ import annotations

import re
import threading
import time

ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


class Playback:
    def __init__(self):
        self.lock = threading.RLock()
        self.generation = 0
        self.utterance_id = None
        self.status = "idle"
        self.duration_ms = 0
        self.speech_boundaries = []
        self.event_seq = 0
        self.closed = False
        self.created = self.touched = time.monotonic()

    def accept(self, generation, utterance_id):
        with self.lock:
            if self.closed or type(generation) is not int or generation != self.generation:
                raise ValueError("Stale generation")
            if not isinstance(utterance_id, str) or not ID.fullmatch(utterance_id):
                raise ValueError("Invalid utterance")
            if self.status in {"preparing", "speaking"}:
                raise ValueError("Another utterance is active")
            self.utterance_id = utterance_id
            self.status = "preparing"
            self.duration_ms = 0
            self.speech_boundaries = []
            self.event_seq += 1
            self.touched = time.monotonic()

    def current(self, event):
        return (not self.closed and event.get("generation") == self.generation
                and event.get("utterance_id") == self.utterance_id)

    def notify(self, event):
        with self.lock:
            if not self.current(event):
                return False
            state = {"start": "speaking", "end": "ended", "error": "error"}.get(event.get("status"))
            if state is None or self.status in {"ended", "interrupted", "error"}:
                return False
            self.status = state
            self.duration_ms = max(0, min(1800000, int(event.get("duration_ms", self.duration_ms))))
            if state == "speaking":
                self.speech_boundaries = [dict(boundary) for boundary in event.get("speech_boundaries", [])]
            self.event_seq += 1
            return True

    def interrupt(self, generation):
        with self.lock:
            if type(generation) is not int or generation < self.generation or generation <= 0:
                raise ValueError("Stale interrupt")
            if generation == self.generation:
                return False  # Retried interrupt must not clear a new utterance.
            self.generation = generation
            self.utterance_id = None
            self.duration_ms = 0
            self.speech_boundaries = []
            self.status = "interrupted"
            self.event_seq += 1
            self.touched = time.monotonic()
            return True

    def snapshot(self):
        with self.lock:
            self.touched = time.monotonic()
            return {"speaking": self.status == "speaking", "generation": self.generation,
                    "utterance_id": self.utterance_id, "status": self.status,
                    "duration_ms": self.duration_ms, "event_seq": self.event_seq,
                    "speech_boundaries": [dict(boundary) for boundary in self.speech_boundaries]}
