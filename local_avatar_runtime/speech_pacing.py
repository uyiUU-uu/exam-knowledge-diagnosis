"""Small pitch-preserving corrections for unusually fast/slow Chinese clauses.

This operates on real 16 kHz PCM before lip inference. Caption endpoints are
computed afterwards from the resulting samples, never from character timers.
"""
from __future__ import annotations

import re
import numpy as np
from scipy.signal import correlate

SAMPLE_RATE = 16000
MIN_CPS, MAX_CPS = 4.2, 5.6
MIN_TEMPO, MAX_TEMPO = .90, 1.10


def stretch_voice(pcm, tempo):
    """WSOLA overlap/add: tempo changes duration without changing sample rate."""
    source = np.asarray(pcm, dtype=np.float32)
    if source.ndim != 1 or not source.size or not np.isfinite(source).all():
        raise ValueError("Invalid speech PCM")
    if type(tempo) not in {int, float} or not np.isfinite(tempo) or not MIN_TEMPO <= tempo <= MAX_TEMPO:
        raise ValueError("Invalid bounded speech tempo")
    if abs(tempo - 1) < .001 or source.size < 1280:
        return source.copy()
    hop, window, search = 320, 640, 120
    length = round(source.size / tempo)
    padded = np.pad(source, (window, window * 2))
    output = np.zeros(length + window, dtype=np.float32)
    fade = np.linspace(0, 1, hop, dtype=np.float32)
    previous = padded[window:window * 2].copy()
    output[:window] = previous
    for position in range(hop, length, hop):
        expected = window + round(position * tempo)
        begin = max(window, expected - search)
        end = min(window + source.size - window + 1, expected + search + 1)
        begin = min(begin, end - 1)
        candidates = padded[begin:end + hop - 1]
        reference = previous[hop:]
        scores = correlate(candidates, reference, mode="valid", method="direct")
        energies = np.convolve(candidates * candidates, np.ones(hop, dtype=np.float32), mode="valid")
        scores = scores / np.sqrt(np.maximum(energies, 1e-12))
        chosen = begin + int(np.argmax(scores))
        current = padded[chosen:chosen + window]
        output[position:position + hop] = previous[hop:] * (1 - fade) + current[:hop] * fade
        output[position + hop:position + window] = current[hop:]
        previous = current
    result = output[:length]
    # Anchor the real ending: correlation alone can choose an earlier quiet
    # window and the duration crop would otherwise omit a final consonant.
    tail = source[-window:]
    result[-window:-hop] = result[-window:-hop] * (1 - fade) + tail[:hop] * fade
    result[-hop:] = tail[hop:]
    return result


def pace_clause(pcm, text):
    """Correct only clear Chinese speech; preserve code, short cues and pauses."""
    source = np.asarray(pcm, dtype=np.float32)
    if source.ndim != 1 or not source.size or not np.isfinite(source).all():
        raise ValueError("Invalid speech PCM")
    chinese = len(re.findall(r"[\u3400-\u9fff]", text))
    if chinese < 8 or re.search(r"[A-Za-z0-9`{}=<>]", text) or source.size < SAMPLE_RATE:
        return source, {"tempo": 1.0, "adjusted": False}
    blocks = np.pad(source, (0, (-source.size) % 320)).reshape(-1, 320)
    rms = np.sqrt(np.mean(blocks * blocks, axis=1))
    active = np.flatnonzero(rms > max(.003, float(rms.max()) * .08))
    if not active.size:
        return source, {"tempo": 1.0, "adjusted": False}
    start, end = int(active[0] * 320), min(source.size, int((active[-1] + 1) * 320))
    seconds = (end - start) / SAMPLE_RATE
    if seconds < .8:
        return source, {"tempo": 1.0, "adjusted": False}
    cps = chinese / seconds
    tempo = float(np.clip(MIN_CPS / cps if cps < MIN_CPS else MAX_CPS / cps if cps > MAX_CPS else 1.,
                         MIN_TEMPO, MAX_TEMPO))
    if abs(tempo - 1) < .01:
        return source, {"tempo": 1.0, "adjusted": False, "input_cps": round(cps, 3)}
    middle = stretch_voice(source[start:end], tempo)
    result = np.concatenate((source[:start], middle, source[end:])).astype(np.float32, copy=False)
    return result, {"tempo": round(tempo, 4), "adjusted": True,
                    "input_cps": round(cps, 3), "output_cps": round(chinese / (middle.size / SAMPLE_RATE), 3)}
