"""One-shot, resumable installation into the user-selected local avatar directory.

Does not change the grading Python, .env, keys, student data, original portrait,
or start upstream's public app. Run with --no-start to prepare only.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import msvcrt
import os
import subprocess
import sys
from pathlib import Path

SOURCES = {
    "LiveTalking": ("https://github.com/lipku/LiveTalking.git", "b3e7490a20e7a6330492f8a6ea8200a5d50279d1"),
    "MuseTalk": ("https://github.com/TMElyralab/MuseTalk.git", "0a89dec45a0192b824e3cf4daf96c239440c5ed8"),
}
HERE = Path(__file__).resolve().parent


def wait_process(pid):
    """Wait for an explicitly selected existing installer, never terminate it."""
    if not pid:
        return
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.OpenProcess(0x100000, False, pid)
    if handle:
        try:
            kernel.WaitForSingleObject(handle, 0xFFFFFFFF)
        finally:
            kernel.CloseHandle(handle)


def run(command, **kwargs):
    subprocess.run([str(part) for part in command], check=True, **kwargs)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path("D:/数字人"))
    parser.add_argument("--python", type=Path, default=Path.home() / ".cache/codex-runtimes/codex-primary-runtime/dependencies/python/python.exe")
    parser.add_argument("--wait-cuda-pid", type=int)
    parser.add_argument("--wait-model-pid", type=int)
    parser.add_argument("--no-start", action="store_true")
    args = parser.parse_args()
    root = args.root.resolve()
    if os.name != "nt":
        raise RuntimeError("This runtime uses Windows offline speech")
    if root == root.parent or root in {Path.home(), HERE.parent}:
        raise RuntimeError("Select a dedicated avatar directory")
    root.mkdir(parents=True, exist_ok=True)
    lock = (root / "setup.lock").open("a+b")
    lock.seek(0)
    if not lock.read(1):
        lock.write(b"0")
        lock.flush()
    lock.seek(0)
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        print("Another local-avatar setup is running; no duplicate installation started.", flush=True)
        return 2

    def stage(name):
        print(f"Local avatar setup: {name}", flush=True)
        temp = root / "setup-status.tmp"
        temp.write_text(json.dumps({"stage": name, "ready": False}), encoding="utf-8")
        temp.replace(root / "setup-status.json")

    try:
        stage("sources")
        for folder, (url, revision) in SOURCES.items():
            destination = root / folder
            if not destination.exists():
                run(["git", "init", destination], stdout=subprocess.DEVNULL)
                run(["git", "-C", destination, "remote", "add", "origin", url])
                run(["git", "-C", destination, "fetch", "--depth", "1", "origin", revision])
                run(["git", "-C", destination, "checkout", "--detach", "FETCH_HEAD"])
            actual = subprocess.check_output(["git", "-C", str(destination), "rev-parse", "HEAD"], text=True).strip()
            if actual != revision:
                raise RuntimeError("Existing source revision differs; preserved, not overwritten")
        original = root / "assets/teacher-original.jpg"
        if not original.is_file():
            raise RuntimeError("Place the user-owned original photo in assets/teacher-original.jpg first")
        if not args.python.is_file():
            raise RuntimeError("Python 3.12 is required; specify its absolute path with --python")
        stage("environment")
        uv = root / "bootstrap/bin/uv.exe"
        if not uv.is_file():
            run([sys.executable, "-m", "pip", "install", "--target", root / "bootstrap", "uv==0.12.23"])
        python = root / "venv/Scripts/python.exe"
        if not python.is_file():
            run([uv, "venv", "--python", args.python, root / "venv"])
        run([python, "-c", "import sys; assert sys.version_info[:2] == (3,12), 'Python 3.12 required'"])
        env = os.environ.copy()
        env.update(UV_CACHE_DIR=str(root / "cache/uv"), UV_HTTP_TIMEOUT="1200", UV_LOCK_TIMEOUT="21600")
        stage("cuda-download")
        wait_process(args.wait_cuda_pid)
        gpu_present = subprocess.run([python, "-c", "import importlib.metadata as m; assert m.version('torch')=='2.9.1+cu128'; assert m.version('torchvision')=='0.24.1+cu128'; assert m.version('torchaudio')=='2.9.1+cu128'"],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
        if not gpu_present:
            run([sys.executable, HERE / "fetch_cuda_wheels.py", "--root", root])
            directory = root / "cache/cuda-wheels"
            run([uv, "pip", "install", "--python", python, "--index-url", "https://pypi.org/simple",
                 directory / "torch-2.9.1+cu128-cp312-cp312-win_amd64.whl",
                 directory / "torchvision-0.24.1+cu128-cp312-cp312-win_amd64.whl",
                 directory / "torchaudio-2.9.1+cu128-cp312-cp312-win_amd64.whl"], env=env)
        stage("media-dependencies")
        run([uv, "pip", "install", "--python", python, "--index-url", "https://pypi.org/simple",
             "-c", HERE / "constraints-cuda.txt", "-r", HERE / "requirements.txt"], env=env)
        stage("model-download-and-verification")
        wait_process(args.wait_model_pid)
        run([sys.executable, HERE / "download_models.py", "--root", root])
        stage("cuda-and-offline-speech-check")
        from start import runtime_environment
        safe_env = runtime_environment(root)
        run([python, HERE / "check.py", "--root", root], env=safe_env)
        stage("prepare-own-avatar")
        run([python, HERE / "prepare_avatar.py", "--root", root], env=safe_env)
        stage("prepared-not-yet-media-accepted")
        if not args.no_start:
            run([sys.executable, HERE / "start.py", "--root", root])
            stage("real-media-acceptance")
            run([python, HERE / "smoke_media.py", "--root", root,
                 "--output", root / "logs/media-acceptance.json"], env=safe_env)
            stage("local-media-tested-browser-check-required")
        return 0
    except (OSError, subprocess.SubprocessError, RuntimeError) as error:
        stage("failed")
        # Never print full command exceptions or remote URLs/bodies.
        print(f"Setup stopped ({type(error).__name__}); original and partial downloads preserved.", flush=True)
        return 1
    finally:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        lock.close()


if __name__ == "__main__":
    raise SystemExit(main())
