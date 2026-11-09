"""Stop safety tests: every process operation is faked; no process is killed."""
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from local_avatar_runtime import stop


@pytest.fixture
def worker(tmp_path, monkeypatch):
    root = tmp_path / "avatar"
    root.mkdir()
    record = root / "worker-pid.json"
    record.write_text(json.dumps({"pid": 12345, "root": str(root)}), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["stop", "--root", str(root)])
    monkeypatch.setattr(stop, "os", SimpleNamespace(name="nt", environ={"SystemRoot": "C:/Windows"}))
    calls = []
    process = {
        "ExecutablePath": str(root / "venv/Scripts/python.exe"),
        "CommandLine": subprocess.list2cmdline([str(root / "venv/Scripts/python.exe"),
                                              str(Path(stop.__file__).with_name("server.py")), "--root", str(root)]),
    }
    state = {"process": process, "kill_fails": False}

    def run(command, **kwargs):
        calls.append(command)
        if command[0].endswith("taskkill.exe"):
            if state["kill_fails"]:
                raise subprocess.CalledProcessError(1, command)
            return SimpleNamespace(returncode=0)
        return SimpleNamespace(stdout=json.dumps(state["process"]), returncode=0)

    monkeypatch.setattr(stop.subprocess, "run", run)
    # Attribute is absent on non-Windows; fake tests should still collect safely.
    monkeypatch.setattr(stop.subprocess, "CREATE_NO_WINDOW", 0, raising=False)
    return root, record, calls, state


@pytest.mark.parametrize("metadata", [None, [], {}, {"pid": True}, {"pid": -1}, {"pid": 2 ** 31}])
def test_bad_record_never_operates_on_a_process(worker, metadata):
    root, record, calls, _ = worker
    if isinstance(metadata, dict):
        metadata = {"root": str(root), **metadata}
    record.write_text(json.dumps(metadata), encoding="utf-8")
    assert stop.main() == 1
    assert calls == []


def test_different_root_never_queries_a_process(worker):
    root, record, calls, _ = worker
    record.write_text(json.dumps({"pid": 12345, "root": str(root / "other")}), encoding="utf-8")
    assert stop.main() == 1
    assert calls == []


@pytest.mark.parametrize("process", [None, [], {}, {"ExecutablePath": "C:/wrong/python.exe", "CommandLine": "server.py"}])
def test_missing_or_wrong_process_identity_never_kills(worker, process):
    _, _, calls, state = worker
    state["process"] = process
    assert stop.main() == 1
    assert len(calls) == 1
    assert all(not command[0].endswith("taskkill.exe") for command in calls)


@pytest.mark.parametrize("missing", ["server.py", "root"])
def test_python_path_alone_does_not_authorize_termination(worker, missing):
    root, _, calls, state = worker
    command = state["process"]["CommandLine"]
    target = str(root) if missing == "root" else str(Path(stop.__file__).with_name("server.py"))
    state["process"]["CommandLine"] = command.replace(target, "other")
    assert stop.main() == 1
    assert len(calls) == 1


def test_only_exact_verified_worker_pid_is_stopped_and_files_preserved(worker, capsys):
    _, record, calls, _ = worker
    assert stop.main() == 0
    assert len(calls) == 2
    assert calls[1][1:] == ["/PID", "12345", "/T", "/F"]
    assert record.exists()
    assert "education backend unchanged" in capsys.readouterr().out


@pytest.mark.parametrize("different", ["root", "script_suffix", "extra_argument"])
def test_root_substring_or_script_prefix_cannot_authorize_wrong_command(worker, different):
    root, _, calls, state = worker
    script = Path(stop.__file__).with_name("server.py")
    arguments = [str(root / "venv/Scripts/python.exe"), str(script), "--root", str(root)]
    if different == "root":
        arguments[3] = str(root / "another")
    elif different == "script_suffix":
        arguments[1] = str(script) + "_other.py"
    else:
        arguments.extend(["--root", str(root / "another")])
    state["process"]["CommandLine"] = subprocess.list2cmdline(arguments)
    assert stop.main() == 1
    assert len(calls) == 1


def test_failed_termination_does_not_claim_nothing_was_stopped(worker, capsys):
    _, _, calls, state = worker
    state["kill_fails"] = True
    assert stop.main() == 1
    assert len(calls) == 2
    output = capsys.readouterr().out
    assert "result could not be confirmed" in output
    assert "Nothing stopped" not in output


def test_oversized_record_never_queries_a_process(worker):
    _, record, calls, _ = worker
    record.write_text(" " * 4097, encoding="utf-8")
    assert stop.main() == 1
    assert calls == []
