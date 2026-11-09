"""Explicitly stop only the recorded isolated worker, never the education API."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path("D:/数字人"))
    args = parser.parse_args()
    root = args.root.resolve()
    record = root / "worker-pid.json"
    if os.name != "nt" or not record.is_file() or record.stat().st_size > 4096:
        print("No recorded Windows local-avatar worker. Nothing stopped.")
        return 1
    try:
        metadata = json.loads(record.read_text(encoding="utf-8"))
        if not isinstance(metadata, dict):
            raise ValueError("Invalid worker record")
        pid = metadata["pid"]
        if type(pid) is not int or not 1 < pid < 2 ** 31 or Path(metadata["root"]).resolve() != root:
            raise ValueError("Invalid worker record")
        system = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32"
        command = ("[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new(); "
                   f"Get-CimInstance Win32_Process -Filter 'ProcessId = {pid}' | "
                   "Select-Object ExecutablePath,CommandLine | ConvertTo-Json -Compress")
        result = subprocess.run([str(system / "WindowsPowerShell/v1.0/powershell.exe"), "-NoProfile", "-NonInteractive", "-Command", command],
                                capture_output=True, text=True, encoding="utf-8", check=True,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        process = json.loads(result.stdout.lstrip("\ufeff"))
        if not isinstance(process, dict):
            raise ValueError("Recorded worker is not running")
        expected_python = root / "venv/Scripts/python.exe"
        expected_script = Path(__file__).resolve().with_name("server.py")
        actual_command = str(process.get("CommandLine", "")).replace("/", "\\").casefold()
        # Match the exact argv rendered by start.py/Popen. A root substring
        # anywhere in the command is insufficient: the Python path itself
        # contains it even if --root points at another directory.
        expected_command = subprocess.list2cmdline([str(expected_python), str(expected_script),
                                                    "--root", str(root)]).replace("/", "\\").casefold()
        if (Path(process.get("ExecutablePath") or "").resolve() != expected_python.resolve()
                or actual_command != expected_command):
            raise ValueError("Recorded process does not match the isolated worker")
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        print("Worker identity could not be verified. Nothing stopped.")
        return 1
    # Terminate this verified worker's process tree only (venv redirector may
    # own a base-Python child). No file operation or unrelated PID is issued.
    try:
        subprocess.run([str(system / "taskkill.exe"), "/PID", str(pid), "/T", "/F"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True,
                       creationflags=subprocess.CREATE_NO_WINDOW)
        print("Isolated local-avatar worker stopped. No files deleted; education backend unchanged.")
        return 0
    except (OSError, subprocess.SubprocessError):
        print("Worker stop result could not be confirmed. No files deleted; education backend unchanged.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
