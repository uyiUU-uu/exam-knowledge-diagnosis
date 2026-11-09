"""Launch the private worker hidden; no changes to the education server or keys."""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
HEALTH_URL = "http://127.0.0.1:8010/local/health"
MAX_HEALTH_BYTES = 4096


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """The private worker's health endpoint must never redirect off loopback."""

    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def runtime_environment(root):
    # This worker is offline apart from local RTC. An allowlist avoids inheriting
    # cloud credentials under arbitrary names (not just *_API_KEY / *_TOKEN),
    # proxy settings or another Python/CUDA environment's DLL search paths.
    allowed = {
        "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "COMSPEC", "USERPROFILE",
        "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA",
        "ALLUSERSPROFILE", "PUBLIC", "PROGRAMFILES", "PROGRAMFILES(X86)",
        "PROGRAMW6432", "COMMONPROGRAMFILES", "COMMONPROGRAMFILES(X86)",
        "COMMONPROGRAMW6432", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
        "PROCESSOR_ARCHITEW6432", "PROCESSOR_IDENTIFIER", "OS",
        "CUDA_VISIBLE_DEVICES", "CUDA_DEVICE_ORDER",
    }
    env = {key: value for key, value in os.environ.items() if key.upper() in allowed}
    env["PYTHONNOUSERSITE"] = "1"
    env["PYTHONUTF8"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    windows = Path(os.environ.get("SystemRoot", "C:/Windows"))
    env["PATH"] = os.pathsep.join(map(str, (root / "venv/Scripts", windows / "System32", windows)))
    return env


def healthy():
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        with opener.open(HEALTH_URL, timeout=2) as response:
            content_type = str(response.headers.get("Content-Type", "")).split(";", 1)[0].strip().lower()
            if response.status != 200 or content_type != "application/json":
                return False
            content = response.read(MAX_HEALTH_BYTES + 1)
            if len(content) > MAX_HEALTH_BYTES:
                return False
            value = json.loads(content)
        return (isinstance(value, dict) and value.get("ready") is True
                and value.get("protocol") == "c-edu-local-avatar-v1"
                and value.get("provider") == "musetalk" and value.get("local_only") is True)
    except (OSError, ValueError, UnicodeError, RecursionError):
        return False


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path("D:/数字人"))
    parser.add_argument("--timeout", type=int, default=180)
    args = parser.parse_args()
    root = args.root.resolve()
    if healthy():
        print("Existing local avatar worker is ready.")
        return 0
    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", 8010)) == 0:
            print("Port 8010 is occupied by an incompatible worker; nothing was stopped.")
            return 1
    python = root / "venv/Scripts/python.exe"
    ready = root / "LiveTalking/data/avatars/teacher_photo_v1/ready.json"
    if not python.is_file() or not ready.is_file():
        print("Local avatar is not prepared. Run local_avatar_runtime/setup.py first.")
        return 1
    logs = root / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    # Anaconda's OpenMP/search path must not contaminate this isolated runtime.
    env = runtime_environment(root)
    with (logs / "worker.log").open("ab") as output:
        process = subprocess.Popen([str(python), str(HERE / "server.py"), "--root", str(root)],
                                   cwd=str(root), env=env, stdout=output, stderr=subprocess.STDOUT,
                                   creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)
    (root / "worker-pid.json").write_text(json.dumps({"pid": process.pid, "root": str(root)}), encoding="utf-8")
    deadline = time.monotonic() + max(1, min(args.timeout, 600))
    while time.monotonic() < deadline:
        if healthy():
            print("Private local avatar ready. Media QA / browser playback still require validation.")
            return 0
        if process.poll() is not None:
            print("Worker failed to start; inspect local logs/worker.log. No key or photo was uploaded.")
            return 1
        time.sleep(1)
    print("Worker loading exceeded wait. It remains running; check its local health later.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
