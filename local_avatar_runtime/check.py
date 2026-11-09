"""Real, synthetic-data preflight; successful imports alone are not media QA."""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path("D:/数字人"))
    parser.add_argument("--speech-only", action="store_true", help="Verify offline voice before CUDA installation finishes")
    parser.add_argument("--cancel-check", action="store_true", help="Also verify synthesis can be interrupted without retaining temporary WAV")
    args = parser.parse_args()
    import numpy as np
    from windows_speech import synthesize
    result = {"gpu_checked": False}
    if not args.speech_only:
        import torch
        if not torch.cuda.is_available() or torch.version.cuda != "12.8":
            raise RuntimeError("Expected isolated CUDA 12.8 GPU runtime")
        value = torch.ones((64, 64), device="cuda", dtype=torch.float16)
        product = value @ value
        torch.cuda.synchronize()
        if float(product[0, 0]) != 64:
            raise RuntimeError("CUDA arithmetic failed")
        result.update(gpu_checked=True, gpu=torch.cuda.get_device_name(0), torch=torch.__version__, cuda=torch.version.cuda)
    audio = synthesize("二十五除以三，整数除法得八。八取余三，余数为二。", args.root / "cache/tts")
    rms = float(np.sqrt(np.mean(audio ** 2)))
    if not np.isfinite(audio).all() or rms < .001 or len(audio) < 16000:
        raise RuntimeError("Offline speech did not produce usable PCM")
    result.update(sample_rate=16000, speech_seconds=round(len(audio) / 16000, 2), speech_rms=round(rms, 5))
    if args.cancel_check:
        import time
        before = time.monotonic()
        try:
            synthesize("二十五除以三，整数除法得八。" * 80, args.root / "cache/tts",
                       lambda: time.monotonic() - before < .1)
        except RuntimeError as error:
            if str(error) != "Offline speech cancelled or timed out":
                raise
            result["speech_cancelled"] = True
            result["cancellation_seconds"] = round(time.monotonic() - before, 3)
        else:
            raise RuntimeError("Long offline speech completed without exercising cancellation")
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
