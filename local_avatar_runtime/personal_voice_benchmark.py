"""Actual offline own-voice PCM, cancellation, and warm-process acceptance."""
from __future__ import annotations

import argparse
import json
import threading
import time
from pathlib import Path

from personal_voice import PersonalVoice
from personal_voice_setup import SOURCE_REVISION, verify


def main():
    import numpy as np
    import soundfile as sf
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path("D:/数字人/personal-voice"))
    parser.add_argument("--device", choices=("cuda", "cpu"), default="cuda")
    args = parser.parse_args()
    root = args.root.resolve()
    verify(root)
    reference = json.loads((root / "reference.json").read_text(encoding="utf-8"))
    voice = PersonalVoice(root, device=args.device)
    output = root / "acceptance"
    output.mkdir(parents=True, exist_ok=True)
    try:
        initialization = voice.prepare()
        warm = []
        demo = "同学你好，我们先看整型除法。二十五除以三，整数部分是八。八对三取余，结果是二。"
        for text in ("同学你好，我们开始今天的讲解。", demo):
            begin = time.monotonic()
            pcm, boundaries = voice.synthesize(text, with_boundaries=True)
            warm.append({"elapsed_seconds": time.monotonic() - begin, **voice.last_metrics,
                         "rms": float(np.sqrt(np.mean(pcm ** 2))),
                         "peak": float(np.max(np.abs(pcm))),
                         "clipping_fraction": float(np.mean(np.abs(pcm) >= .999)),
                         "finite": bool(np.isfinite(pcm).all()),
                         "actual_sentence_endpoints": boundaries})
        sf.write(str(output / "own-voice-classroom-demo.wav"), pcm, 16000, subtype="PCM_16")
        current = threading.Event()
        current.set()
        result = {}
        def run_cancel():
            begin = time.monotonic()
            try:
                voice.synthesize(demo * 8, is_current=current.is_set, with_boundaries=True)
                result["cancelled"] = False
            except RuntimeError:
                result["cancelled"] = True
            result["elapsed_seconds"] = time.monotonic() - begin
        thread = threading.Thread(target=run_cancel)
        thread.start()
        time.sleep(.25)
        cancel_at = time.monotonic()
        current.clear()
        thread.join(timeout=10)
        result["completion_after_cancel_seconds"] = time.monotonic() - cancel_at
        result["thread_finished"] = not thread.is_alive()
        resumed, resumed_boundaries = voice.synthesize("好的，我们继续讲解。", with_boundaries=True)
        result["resumed_finite_pcm"] = bool(resumed.size > 1600 and np.isfinite(resumed).all())
        result["resumed_sentence_endpoint"] = bool(resumed_boundaries)
        accepted = (all(item["finite"] and item["rms"] > .003 and item["peak"] <= 1.05
                        and item["clipping_fraction"] < .03 for item in warm)
                    and result.get("cancelled") and result["thread_finished"]
                    and result["resumed_finite_pcm"] and result["resumed_sentence_endpoint"])
        report = {"passed": bool(accepted), "engine": "GPT-SoVITS-v2-zero-shot",
                  "reference_mode": reference["reference_mode"],
                  "transcript_reviewed": reference.get("transcript_reviewed", False),
                  "source_revision": SOURCE_REVISION, "source_sha256": reference["metrics"]["source_sha256"],
                  "reference_sha256": reference["metrics"]["reference_sha256"],
                  "initialization": initialization, "warm_synthesis": warm, "cancellation": result,
                  "local_only": True, "uploads": False,
                  "quality_manual_needed": True,
                  "latency_acceptable": warm[-1]["elapsed_seconds"] < min(8, warm[-1]["duration_seconds"] * .9),
                  "naturalness_and_identity_similarity_not_automatically_proven": True}
        (output / "pcm-acceptance.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        if accepted:
            ready = {"schema": 1, "ready": True, "engine": report["engine"],
                     "local_only": True, "reference_mode": report["reference_mode"],
                     "source_revision": SOURCE_REVISION, "source_sha256": report["source_sha256"],
                     "reference_sha256": report["reference_sha256"], "quality_manual_needed": True,
                     "latency_acceptable": report["latency_acceptable"],
                     "acceptance_report": "acceptance/pcm-acceptance.json"}
            temporary = root / "ready.json.tmp"
            temporary.write_text(json.dumps(ready, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(root / "ready.json")
        print(json.dumps({"passed": accepted, "local_only": True,
                          "warm_synthesis_seconds": warm[-1]["elapsed_seconds"],
                          "pcm_duration_seconds": warm[-1]["duration_seconds"],
                          "cancellation": result, "quality_manual_needed": True}))
    finally:
        voice.close()


if __name__ == "__main__":
    main()
