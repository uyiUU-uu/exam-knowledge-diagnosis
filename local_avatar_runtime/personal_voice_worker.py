"""Persistent offline, stdin-only GPT-SoVITS zero-shot worker.

Upstream's public web servers are not started. Narration is never an argument or
log line. Only bounded PCM and metadata cross this private child-process pipe.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import types
import warnings
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from speech_pacing import pace_clause


def sentence_parts(text):
    """Preserve exact substrings, including whitespace and UTF-16 boundaries."""
    if not isinstance(text, str) or not text.strip() or len(text) > 4000 or "\x00" in text:
        raise ValueError("Invalid narration")
    result, start = [], 0
    for match in re.finditer(r"[。！？!?]+(?:[”’\"']*)(?:\s*)", text):
        end = match.end()
        if text[start:end].strip():
            result.append((text[start:end], len(text[:end].encode("utf-16-le")) // 2))
        start = end
    if text[start:].strip():
        result.append((text[start:], len(text.encode("utf-16-le")) // 2))
    elif result and start < len(text):
        previous, _ = result[-1]
        result[-1] = (previous + text[start:], len(text.encode("utf-16-le")) // 2)
    return result


def phrase_parts(text):
    """Natural clauses with genuine PCM endpoints, never guessed word times.

    Keep code fences, quoted strings and bracketed expressions indivisible.
    A long clause is intentionally not sliced at an arbitrary character count.
    """
    if not isinstance(text, str) or not text.strip() or len(text) > 4000 or "\x00" in text:
        raise ValueError("Invalid narration")
    result, start, quote, ticks, depth, escaped = [], 0, None, 0, 0, False
    index = 0
    while index < len(text):
        char = text[index]
        if escaped:
            escaped = False
        elif char == "\\" and quote:
            escaped = True
        elif char == "`" and not quote:
            end = index
            while end < len(text) and text[end] == "`":
                end += 1
            run = end - index
            if not ticks:
                ticks = run
            elif ticks == run:
                ticks = 0
            index = end
            continue
        elif ticks:
            pass
        elif quote:
            if char == quote:
                quote = None
        elif char in {'"', "'", "“", "‘"}:
            quote = {"“": "”", "‘": "’"}.get(char, char)
        elif char in "([{（":
            depth += 1
        elif char in ")] }）".replace(" ", ""):
            depth = max(0, depth - 1)
        elif not depth:
            sentence_end = char in "。！？!?"
            if sentence_end or char in "，、；：," and len(text[start:index + 1].strip()) >= 12:
                end = index + 1
                # Repeated punctuation and whitespace belong to this cue, not
                # a punctuation-only next model request.
                if sentence_end:
                    while end < len(text) and text[end] in "。！？!? \t\r\n":
                        end += 1
                if text[start:end].strip():
                    result.append((text[start:end], len(text[:end].encode("utf-16-le")) // 2,
                                   sentence_end, sentence_end and char in "？?"))
                start = end
                index = end
                continue
        index += 1
    if text[start:].strip():
        result.append((text[start:], len(text.encode("utf-16-le")) // 2, True, False))
    elif result and start < len(text):
        piece, _, sentence_end, question = result[-1]
        result[-1] = (piece + text[start:], len(text.encode("utf-16-le")) // 2, sentence_end, question)
    if result and not result[-1][2]:
        piece, end, _, question = result[-1]
        result[-1] = (piece, end, True, question)
    return result


def load_derived(name, file, replacements=(), extra=None):
    """In-memory compatibility patch, without changing upstream source files."""
    source = file.read_text(encoding="utf-8")
    for before, after in replacements:
        if before not in source:
            raise RuntimeError("Pinned source compatibility signature changed")
        source = source.replace(before, after)
    module = types.ModuleType(name)
    module.__file__ = str(file)
    module.__package__ = name.rpartition(".")[0]
    if extra:
        module.__dict__.update(extra)
    sys.modules[name] = module
    exec(compile(source, str(file), "exec"), module.__dict__)
    return module


def initialize(root, device, progress=lambda stage: None):
    progress("importing-base-libraries")
    from personal_voice_setup import SOURCE_REVISION, verify
    import numpy as np
    import soundfile as sf
    import torch
    import nltk

    progress("verifying-model-assets")
    verify(root)
    source = root / "GPT-SoVITS"
    progress("verifying-source")
    git = Path(os.environ.get("PROGRAMFILES", "C:/Program Files")) / "Git/cmd/git.exe"
    if not git.is_file():
        raise RuntimeError("The verified Git source checker is unavailable")
    revision = subprocess.check_output([str(git), "-C", str(source), "rev-parse", "HEAD"], text=True, timeout=15).strip()
    if revision != SOURCE_REVISION or subprocess.run(
            [str(git), "-C", str(source), "diff", "--quiet", "HEAD"], stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=15).returncode:
        raise RuntimeError("Official voice source revision or tracked contents changed")
    config = json.loads((root / "reference.json").read_text(encoding="utf-8"))
    if not config.get("enabled"):
        raise RuntimeError("Own voice reference is not enabled")
    reference = (root / config["reference"]).resolve()
    if not reference.is_relative_to((root / "reference").resolve()):
        raise RuntimeError("Reference must stay inside the dedicated voice directory")
    if hashlib.sha256(reference.read_bytes()).hexdigest() != config["metrics"]["reference_sha256"]:
        raise RuntimeError("Reference audio changed after preparation")
    if config.get("reference_mode") == "audio-only" and config.get("transcript") == "":
        transcript = ""
    elif config.get("reference_mode") == "reviewed-text" and config.get("transcript_reviewed") is True:
        transcript = config.get("transcript")
        if not isinstance(transcript, str) or not transcript.strip() or len(transcript) > 1000:
            raise RuntimeError("Invalid reviewed reference transcript")
    else:
        raise RuntimeError("Select audio-only reference or a genuinely reviewed transcript")
    os.chdir(source)
    sys.path[:0] = [str(source), str(source / "GPT_SoVITS")]
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                      HF_HUB_DISABLE_TELEMETRY="1", TOKENIZERS_PARALLELISM="false",
                      NLTK_DATA=str(root / "resources/nltk_data"))
    nltk.data.path.insert(0, str(root / "resources/nltk_data"))

    progress("preparing-text-runtime")
    # Pure-Python jieba implements the same public segmentation API, avoiding a
    # machine-wide Visual C++ toolchain installation just for jieba_fast.
    import jieba
    import jieba.posseg
    sys.modules["jieba_fast"] = jieba
    sys.modules["jieba_fast.posseg"] = jieba.posseg

    # Explicit mixed Chinese/ASCII chunks never run an online language detector.
    # English stays English; C operators are already expanded by SpeechText.
    class LocalLanguageSegments:
        @staticmethod
        def getTexts(text, default_lang=""):
            pieces = []
            for match in re.finditer(r"[A-Za-z]+(?:['’][A-Za-z]+)*|[^A-Za-z]+", text):
                value = match.group()
                language = "en" if re.search("[A-Za-z]", value) else (default_lang or "zh")
                if pieces and pieces[-1]["lang"] == language:
                    pieces[-1]["text"] += value
                else:
                    pieces.append({"lang": language, "text": value})
            return pieces
    language_module = types.ModuleType("text.LangSegmenter")
    language_module.LangSegmenter = LocalLanguageSegments
    sys.modules["text.LangSegmenter"] = language_module

    import text
    load_derived("text.chinese2", source / "GPT_SoVITS/text/chinese2.py",
                 (("is_g2pw = True  #", "is_g2pw = False  #"),))
    # Do not globally override torch.load or disable PyTorch's safe policy. The
    # two fixed GPT/v2 loaders themselves use weights_only=True in memory.
    load_derived("process_ckpt", source / "GPT_SoVITS/process_ckpt.py",
                 (("weights_only=False", "weights_only=True"),))
    # Use HF's meta/assign loader and the final inference dtype from the start.
    # Constructing RoBERTa in fp32 then converting it temporarily doubles host
    # RAM; with a loaded MuseTalk model, that causes avoidable page-file stalls.
    load_derived("feature_extractor.cnhubert", source / "GPT_SoVITS/feature_extractor/cnhubert.py",
                 (("HubertModel.from_pretrained(base_path, local_files_only=True)",
                   "HubertModel.from_pretrained(base_path, local_files_only=True, low_cpu_mem_usage=True, torch_dtype=_personal_model_dtype)"),),
                 {"_personal_model_dtype": torch.float16 if device == "cuda" else torch.float32})

    def reference_audio_load(path):
        path = Path(path).resolve()
        if path != reference:
            raise RuntimeError("Only the verified own reference audio may be loaded")
        values, rate = sf.read(str(path), dtype="float32", always_2d=True)
        return torch.from_numpy(values.T.copy()), rate

    progress("importing-tts-runtime")
    module = load_derived("TTS_infer_pack.TTS", source / "GPT_SoVITS/TTS_infer_pack/TTS.py",
                          (("weights_only=False", "weights_only=True"),
                           ("torchaudio.load(", "_personal_audio_load("),
                           ("AutoModelForMaskedLM.from_pretrained(base_path)",
                            "AutoModelForMaskedLM.from_pretrained(base_path, local_files_only=True, low_cpu_mem_usage=True, torch_dtype=(torch.float16 if self.configs.is_half else torch.float32))")),
                          {"_personal_audio_load": reference_audio_load})
    # Refuse all outgoing sockets in this dedicated process. No reference,
    # narration, tracking, fallback download, or model request can leave it.
    def deny_network(*args, **kwargs):
        raise RuntimeError("Personal voice inference is offline")
    socket.socket.connect = deny_network
    socket.socket.connect_ex = deny_network
    socket.create_connection = deny_network

    if device not in {"cpu", "cuda"}:
        raise RuntimeError("Select an explicit inference device")
    if device == "cuda" and not torch.cuda.is_available():
        raise RuntimeError("CUDA requested but unavailable")
    torch.set_num_threads(4)
    models = root / "models/gpt"
    settings = module.TTS_Config({"custom": {
        "device": device, "is_half": device == "cuda", "version": "v2",
        "t2s_weights_path": str(models / "gpt.ckpt"),
        "vits_weights_path": str(models / "sovits.pth"),
        "bert_base_path": str(models / "chinese-roberta-wwm-ext-large"),
        "cnhuhbert_base_path": str(models / "chinese-hubert-base"),
    }})
    (root / "cache").mkdir(parents=True, exist_ok=True)
    settings.configs_path = str(root / "cache/infer.yaml")
    progress("loading-tts-models")
    engine = module.TTS(settings)
    return engine, reference, transcript, torch


def _phrase_groups(text):
    """Keep protected sentence spans together for one model invocation."""
    group = []
    for part in phrase_parts(text):
        group.append(part)
        if part[2]:
            yield group
            group = []


def _fragment_plan(engine, group):
    """Map the engine's actual pre-segmentation to complete source clauses.

    The pinned GPT-SoVITS fragment API yields one PCM per pre-segment when
    batch_size=1 and bucket/streaming modes are off. Its preprocessor can merge
    short clauses and add punctuation, so counting our input lines is unsafe.
    Probe that same preprocessor and accept only exact, contiguous source spans
    (plus its added Chinese full stops). Newlines inside a protected expression
    and any unrecognised transformation use a single sentence-wide cue instead.
    """
    original = "".join(part[0] for part in group)
    pre_seg = getattr(getattr(engine, "text_preprocessor", None), "pre_seg_text", None)
    if not callable(pre_seg) or any("\n" in part[0] or "\r" in part[0] for part in group):
        return original, None
    target = "\n".join(part[0] for part in group)
    segments = pre_seg(target, "zh", "cut0")
    if not isinstance(segments, list) or not segments or any(not isinstance(value, str) or not value for value in segments):
        return original, None
    spans, cursor = [], 0
    for index, segment in enumerate(segments):
        source = ""
        for end in range(cursor, len(group)):
            source += group[end][0]
            # pre_seg_text may prefix the whole input if its first clause is
            # very short, and append a stop when a segment ends in whitespace
            # or punctuation outside its own splits set. Nothing else is
            # discarded, normalised or matched approximately here.
            candidates = {source, source + "。"}
            if index == 0:
                candidates.update({"。" + source, "。" + source + "。"})
            if segment in candidates:
                spans.append(group[end][1])
                cursor = end + 1
                break
        else:
            return original, None
    if cursor != len(group):
        return original, None
    return target, spans


def synthesize(engine, reference, transcript, text, cancelled, *, with_phrases=False):
    import numpy as np
    from scipy.signal import resample_poly
    from math import gcd

    pcm_parts, boundaries, count = [], [], 0
    groups = (_phrase_groups(text) if with_phrases else
              ([(part, end, True, False)] for part, end in sentence_parts(text)))
    start = 0
    for group in groups:
        if cancelled():
            engine.stop()
            raise InterruptedError("Personal voice cancelled")
        end, question = group[-1][1], group[-1][3]
        sentence, fragment_spans = (_fragment_plan(engine, group) if with_phrases else
                                    (group[0][0], None))
        # run() resets upstream's stop flag. A cancellation during the preview
        # must be observed before entering a fresh inference invocation.
        if with_phrases and cancelled():
            engine.stop()
            raise InterruptedError("Personal voice cancelled")
        inputs = {"text": sentence, "text_lang": "zh", "ref_audio_path": str(reference),
                  "prompt_text": transcript, "prompt_lang": "zh", "text_split_method": "cut0",
                  "batch_size": 1, "split_bucket": False, "return_fragment": with_phrases,
                  "streaming_mode": False, "parallel_infer": True, "speed_factor": 1.,
                  "fragment_interval": .08, "top_k": 5, "top_p": 1.,
                  "temperature": 1., "repetition_penalty": 1.35, "seed": 42}
        chunks, chunk_samples = [], 0
        for rate, values in engine.run(inputs):
            if cancelled():
                engine.stop()
                raise InterruptedError("Personal voice cancelled")
            values = np.asarray(values)
            if values.ndim != 1 or values.size == 0 or values.size / rate > 180:
                raise RuntimeError("Invalid synthesized PCM geometry")
            audio = values.astype(np.float32) / 32768. if values.dtype.kind in "iu" else values.astype(np.float32)
            if not np.isfinite(audio).all():
                raise RuntimeError("Synthesized PCM was not finite")
            if rate != 16000:
                divisor = gcd(int(rate), 16000)
                audio = resample_poly(audio, 16000 // divisor, int(rate) // divisor).astype(np.float32)
            chunks.append(audio)
            chunk_samples += audio.size
            if count + chunk_samples > 180 * 16000:
                engine.stop()
                raise RuntimeError("Personal voice exceeded 180 second PCM bound")
        if cancelled():
            engine.stop()
            raise InterruptedError("Personal voice cancelled")
        if not chunks:
            raise RuntimeError("Personal voice returned no PCM")
        # A skipped pre-segment or unexpected extra output must never shift the
        # remaining caption spans. Only the complete sentence result is then
        # observable; no intermediate source/audio correspondence is claimed.
        if fragment_spans is None or len(fragment_spans) != len(chunks):
            chunks, fragment_spans = [np.concatenate(chunks)], [end]
        for pcm, fragment_end in zip(chunks, fragment_spans):
            # Work from this fragment's actual source span and PCM. The engine
            # and sample clock remain unchanged; endpoints below use final PCM.
            fragment_text = text.encode("utf-16-le")[start * 2:fragment_end * 2].decode("utf-16-le")
            pcm, _ = pace_clause(pcm, fragment_text)
            if count + pcm.size > 180 * 16000:
                raise RuntimeError("Personal voice exceeded paced PCM bound")
            if with_phrases:
                boundaries.append({"name": "phrase-start", "char_index": start, "char_end": fragment_end,
                                   "length": 0, "audio_offset_ms": count / 16})
            count += pcm.size
            pcm_parts.append(pcm)
            if with_phrases:
                boundaries.append({"name": "phrase-end", "char_index": fragment_end,
                                   "length": 0, "audio_offset_ms": count / 16})
            start = fragment_end
        if with_phrases:
            # This is actual PCM silence, not a UI timer. The next clause's
            # start offset includes it, so captions and the lip track agree.
            if question:
                silence = np.zeros(19200, dtype=np.float32)  # 1.2 s to think.
                pcm_parts.append(silence)
                count += silence.size
                if count > 180 * 16000:
                    raise RuntimeError("Personal voice exceeded 180 second PCM bound")
        boundaries.append({"name": "sentence-end", "char_index": end,
                           "length": 0, "audio_offset_ms": count / 16})
    return np.concatenate(pcm_parts), boundaries


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cuda")
    args = parser.parse_args()
    wire = sys.stdout
    emit_lock = threading.Lock()
    def emit(payload):
        with emit_lock:
            wire.write(json.dumps(payload, ensure_ascii=True, separators=(",", ":")) + "\n")
            wire.flush()
    # Upstream prints target/ref text and can include input in tracebacks. Its
    # stdout/stderr are never persisted or mixed into the IPC protocol.
    sink = open(os.devnull, "w", encoding="utf-8")
    sys.stdout = sink
    sys.stderr = sink
    start = time.monotonic()
    try:
        with warnings.catch_warnings(record=True) as captured:
            engine, reference, transcript, torch = initialize(args.root.resolve(), args.device,
                lambda stage: emit({"type": "progress", "stage": stage}))
        emit({"type": "ready", "device": args.device, "initialization_seconds": time.monotonic() - start,
              "warnings_count": len(captured), "warning_categories": sorted({w.category.__name__ for w in captured}),
              "gpu_allocated_mb": round(torch.cuda.memory_allocated() / 1048576, 1) if args.device == "cuda" else 0,
              "local_only": True})
    except Exception as error:
        emit({"type": "error", "code": "initialization_failed", "category": type(error).__name__})
        return 1
    state_lock = threading.Lock()
    state = {"id": None, "cancelled": False, "thread": None}

    def work(request):
        identifier = request["id"]
        def cancelled():
            with state_lock:
                return state["id"] != identifier or state["cancelled"]
        begin = time.monotonic()
        try:
            with warnings.catch_warnings(record=True) as captured:
                pcm, boundaries = synthesize(engine, reference, transcript, request["text"], cancelled, with_phrases=True)
            if cancelled():
                raise InterruptedError("Personal voice cancelled")
            emit({"type": "result", "id": identifier,
                  "pcm_f32le": base64.b64encode(pcm.astype("<f4").tobytes()).decode("ascii"),
                  "sample_rate": 16000, "samples": pcm.size, "boundaries": boundaries,
                  "synthesis_seconds": time.monotonic() - begin, "warnings_count": len(captured),
                  "warning_categories": sorted({w.category.__name__ for w in captured}),
                  "gpu_peak_mb": round(torch.cuda.max_memory_allocated() / 1048576, 1) if args.device == "cuda" else 0})
        except Exception as error:
            emit({"type": "error", "id": identifier,
                  "code": "cancelled" if isinstance(error, InterruptedError) else "synthesis_failed",
                  "category": type(error).__name__})
        finally:
            with state_lock:
                if state["id"] == identifier:
                    state["id"] = None

    while True:
        line = sys.stdin.readline(100_001)
        if not line:
            break
        if len(line) > 100_000 or not line.endswith("\n"):
            emit({"type": "error", "code": "invalid_request"})
            break
        try:
            request = json.loads(line)
            command = request.get("command")
            if command == "close":
                break
            if command == "cancel":
                with state_lock:
                    if request.get("id") == state["id"]:
                        state["cancelled"] = True
                        engine.stop()
                continue
            identifier = request.get("id")
            if command != "synthesize" or not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{32}", identifier):
                raise ValueError("Invalid request")
            sentence_parts(request.get("text"))
            with state_lock:
                if state["id"] is not None:
                    raise RuntimeError("Worker busy")
                state.update(id=identifier, cancelled=False)
                thread = threading.Thread(target=work, args=(request,), daemon=True)
                state["thread"] = thread
                thread.start()
        except Exception as error:
            emit({"type": "error", "id": request.get("id") if isinstance(request, dict) else None,
                  "code": "invalid_request", "category": type(error).__name__})
    with state_lock:
        state["cancelled"] = True
        engine.stop()
    sink.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
