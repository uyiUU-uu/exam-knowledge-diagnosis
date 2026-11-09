"""隔离 C 代码判题：仅允许 Docker 沙箱执行，绝不回退到宿主机执行。"""
from __future__ import annotations
import os, subprocess, tempfile
from pathlib import Path

IMAGE = os.environ.get("CODE_RUNNER_IMAGE", "gcc:13")
TIMEOUT = int(os.environ.get("CODE_RUNNER_TIMEOUT", "3"))
MEMORY = os.environ.get("CODE_RUNNER_MEMORY", "128m")

def available():
    return os.environ.get("CODE_RUNNER_ENABLED", "false").lower() == "true" and bool(_docker())

def _docker():
    from shutil import which
    return which("docker")

def judge(code: str, test_cases: list[dict]) -> dict:
    if not available():
        return {"executed": False, "passed": None, "reason": "代码沙箱未启用；未在宿主机执行学生代码", "cases": []}
    if len(code.encode("utf-8")) > 100_000:
        return {"executed": False, "passed": None, "reason": "源码超过 100KB 限制", "cases": []}
    with tempfile.TemporaryDirectory(prefix="cjudge_") as directory:
        root = Path(directory); (root / "main.c").write_text(code, encoding="utf-8")
        compile_cmd = [_docker(), "run", "--rm", "--network", "none", "--memory", MEMORY, "--cpus", "1", "--pids-limit", "64", "--read-only", "-v", f"{root}:/work:rw", "-w", "/work", IMAGE, "sh", "-c", "gcc -O2 -std=c11 main.c -o main"]
        try: build = subprocess.run(compile_cmd, capture_output=True, text=True, timeout=TIMEOUT + 5)
        except subprocess.TimeoutExpired: return {"executed": False,"passed":False,"reason":"编译超时","cases":[]}
        if build.returncode: return {"executed": False,"passed":False,"reason":"编译失败","compile_stderr":build.stderr[:4000],"cases":[]}
        cases=[]
        for case in test_cases:
            run_cmd=[_docker(),"run","--rm","--network","none","--memory",MEMORY,"--cpus","1","--pids-limit","64","--read-only","-v",f"{root}:/work:ro","-w","/work",IMAGE,"sh","-c",f"timeout {TIMEOUT}s ./main"]
            try: result=subprocess.run(run_cmd,input=str(case.get("input", "")),capture_output=True,text=True,timeout=TIMEOUT+5)
            except subprocess.TimeoutExpired: result=None
            actual="" if result is None else result.stdout.strip(); expected=str(case.get("expected_output", case.get("output", ""))).strip()
            if result is None: failure = "timeout"
            elif result.returncode == 124: failure = "timeout"
            elif result.returncode in (137, 139): failure = "resource_limit" if result.returncode == 137 else "runtime_error"
            elif result.returncode != 0: failure = "runtime_error"
            elif actual != expected: failure = "wrong_answer"
            else: failure = None
            cases.append({"passed":failure is None,"failure_type":failure,"actual":actual[:1000],"expected":expected[:1000]})
        return {"executed":True,"passed":all(x["passed"] for x in cases),"reason":"", "cases":cases}
