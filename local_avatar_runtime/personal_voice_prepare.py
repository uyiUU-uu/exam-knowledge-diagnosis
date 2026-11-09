"""Extract and transcribe a user's own reference clip entirely offline."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path


def extract_audio(source, target, start, end):
    import av
    import numpy as np
    import soundfile as sf

    chunks = []
    with av.open(str(source)) as container:
        if not container.streams.audio:
            raise RuntimeError("The source has no audio track")
        resampler = av.AudioResampler(format="fltp", layout="mono", rate=16000)
        for frame in container.decode(audio=0):
            for output in resampler.resample(frame):
                chunks.append(output.to_ndarray().reshape(-1))
        for output in resampler.resample(None):
            chunks.append(output.to_ndarray().reshape(-1))
    if not chunks:
        raise RuntimeError("No decoded reference audio")
    full = np.concatenate(chunks).astype(np.float32)
    selected = full[round(start * 16000):round(end * 16000)]
    if not 3 * 16000 <= selected.size <= 10 * 16000 or not np.isfinite(selected).all():
        raise RuntimeError("Select a finite 3–10 second reference excerpt")
    peak = float(np.max(np.abs(selected)))
    if peak < .001:
        raise RuntimeError("Selected reference contains no meaningful speech")
    gain = min(4., .85 / peak)
    selected = selected * gain
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        existing, existing_rate = sf.read(str(target), dtype="float32")
        if existing_rate != 16000 or existing.shape != selected.shape or np.max(np.abs(existing - selected)) > 1 / 32768 + 1e-7:
            raise RuntimeError("Existing reference differs; preserved")
    else:
        sf.write(str(target), selected, 16000, subtype="PCM_16")
    return selected, {"duration_seconds": selected.size / 16000,
                      "peak_before": peak, "gain": gain,
                      "rms_after": float(np.sqrt(np.mean(selected ** 2))),
                      "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                      "reference_sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
                      "start_seconds": start, "end_seconds": end}


def transcribe(audio, root):
    import numpy as np
    import torch
    from transformers import WhisperForConditionalGeneration, WhisperProcessor

    from personal_voice_setup import verify
    verify(root)
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    torch.set_num_threads(4)
    model_root = root / "models/asr"
    processor = WhisperProcessor.from_pretrained(str(model_root), local_files_only=True)
    model = WhisperForConditionalGeneration.from_pretrained(str(model_root),
             local_files_only=True, use_safetensors=True).eval()
    model.generation_config.forced_decoder_ids = None
    inputs = processor(audio, sampling_rate=16000, return_tensors="pt", return_attention_mask=True)
    candidates = []
    for beams in (1, 5):
        with torch.inference_mode():
            output = model.generate(**inputs, language="chinese", task="transcribe",
                     num_beams=beams, max_new_tokens=192, return_dict_in_generate=True,
                     output_scores=True, do_sample=False)
        transcript = processor.batch_decode(output.sequences, skip_special_tokens=True)[0].strip()
        # Whisper's generation wrapper adds language/task prefixes, whose beam
        # bookkeeping is not compatible with generic transition-score indexing.
        # Score the exact resulting word tokens against the same audio instead.
        with torch.inference_mode():
            sequence = output.sequences
            logits = model(**inputs, decoder_input_ids=sequence[:, :-1]).logits
            labels = sequence[:, 1:]
            token_scores = torch.log_softmax(logits.float(), dim=-1).gather(2, labels.unsqueeze(-1)).squeeze(-1)
            mask = labels < 50257
            scores = token_scores[mask].detach().cpu().numpy()
        candidates.append({"beams": beams, "transcript": transcript,
                           "average_token_log_probability": float(np.mean(scores))})
    return {"engine": "openai/whisper-base", "device": "cpu", "local_only": True,
            "candidates": candidates, "candidates_agree": candidates[0]["transcript"] == candidates[1]["transcript"],
            "transcript": candidates[-1]["transcript"],
            "note": "Automatic ASR candidates require transcript review; agreement is not proof of correctness."}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path("D:/数字人/personal-voice"))
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--start", type=float, default=.2)
    parser.add_argument("--end", type=float, default=9.5)
    args = parser.parse_args()
    root = args.root.resolve()
    target = root / "reference/own-reference.wav"
    audio, metrics = extract_audio(args.source.resolve(), target, args.start, args.end)
    result = {"schema": 1, "reference": "reference/own-reference.wav",
              "metrics": metrics, "asr": transcribe(audio, root),
              "transcript_reviewed": False, "enabled": False,
              "voice_owner": "user-provided-own-voice", "uploads": False}
    config = root / "reference.json"
    if config.exists():
        raise RuntimeError("Existing voice configuration preserved")
    config.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"prepared": True, "duration_seconds": metrics["duration_seconds"],
                      "asr_candidates_agree": result["asr"]["candidates_agree"],
                      "requires_transcript_review": True, "uploads": False}))


if __name__ == "__main__":
    main()
