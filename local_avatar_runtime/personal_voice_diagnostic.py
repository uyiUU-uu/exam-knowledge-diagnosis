"""Read-only standalone stripped-environment own-voice readiness probe."""
from __future__ import annotations

import argparse
import ctypes
import json
import subprocess
import sys
import time
from pathlib import Path


def available_memory_mb():
    class Memory(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong),
                    ("total_physical", ctypes.c_ulonglong), ("available_physical", ctypes.c_ulonglong),
                    ("total_page", ctypes.c_ulonglong), ("available_page", ctypes.c_ulonglong),
                    ("total_virtual", ctypes.c_ulonglong), ("available_virtual", ctypes.c_ulonglong),
                    ("extended", ctypes.c_ulonglong)]
    value = Memory()
    value.length = ctypes.sizeof(value)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(value)):
        raise RuntimeError("Unable to inspect available memory")
    return round(value.available_physical / 1048576)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path("D:/数字人"))
    parser.add_argument("--child", action="store_true")
    parser.add_argument("--warm", action="store_true")
    parser.add_argument("--timeout", type=int, default=45)
    args = parser.parse_args()
    if args.child:
        from personal_voice import PersonalVoice
        voice = PersonalVoice(args.root, timeout=args.timeout)
        began = time.monotonic()
        try:
            value = {"ready": True, "metrics": voice.prepare()}
            if args.warm:
                pcm, boundaries = voice.synthesize("本地语音连接测试。", with_boundaries=True)
                value.update(pcm_samples=pcm.size, endpoints=len(boundaries))
            value.update(elapsed_seconds=time.monotonic() - began, available_memory_mb=available_memory_mb())
            print(json.dumps(value), flush=True)
            return 0
        except Exception as error:
            print(json.dumps({"ready": False, "category": type(error).__name__,
                              "stage": voice.last_metrics.get("initialization_stage", "process-start"),
                              "elapsed_seconds": time.monotonic() - began,
                              "available_memory_mb": available_memory_mb()}), flush=True)
            return 1
        finally:
            voice.close()
    from start import runtime_environment
    command = [str(args.root / "venv/Scripts/python.exe"), str(Path(__file__).resolve()),
               "--root", str(args.root), "--child", "--timeout", str(args.timeout)]
    if args.warm:
        command.append("--warm")
    print(json.dumps({"probe": "stripped-environment", "available_memory_mb": available_memory_mb()}), flush=True)
    result = subprocess.run(command, env=runtime_environment(args.root),
                            cwd=str(args.root), timeout=args.timeout + 30,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            text=True, encoding="utf-8",
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if len(result.stdout) <= 10000:
        for line in result.stdout.splitlines():
            print(json.dumps(json.loads(line)), flush=True)
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
