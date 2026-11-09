"""Keep a local Opus stream alive while cancelled GPU work drains.

Only freshly created zero PCM is eligible, never a re-labelled old frame.
These packets have no utterance event and must not start/finish narration.
"""
from __future__ import annotations


def silence_when_idle(playback, kind, frame_factory):
    if kind != "audio":
        return None
    with playback.lock:
        if playback.closed or playback.status not in {"idle", "interrupted", "preparing"}:
            return None
        frame = frame_factory(format="s16", layout="mono", samples=320)
        frame.planes[0].update(bytes(640))
        frame.sample_rate = 16000
        return frame, {"generation": playback.generation, "_silence_filler": True}
