"""One-click local startup for the education backend and text discussion.

Run ``python start.py`` or double-click start.bat. No model request, microphone
capture, training configuration or private profile is changed by this launcher.
Add ``--with-avatar`` to also start the optional private avatar worker.
Exit codes: 0 = requested services ready; 1 = backend unavailable;
2 = optional avatar requested but unavailable (text discussion remains ready).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser

from local_avatar_runtime import start as avatar_launcher


BASE_DIR = Path(__file__).resolve().parent
BACKEND_PORT = 8001
BACKEND_READY_URL = f"http://127.0.0.1:{BACKEND_PORT}/"
FRONTEND_URL = f"http://127.0.0.1:{BACKEND_PORT}/frontend/index.html"
BACKEND_MESSAGE = "C语言考后薄弱知识点诊断系统 API"
MAX_PUBLIC_JSON_BYTES = 4096
MAX_FRONTEND_BYTES = 2 * 1024 * 1024
BACKGROUND_FLAGS = (getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)) if os.name == "nt" else 0


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(1)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def _public_bytes(url: str, content_type: str, limit: int) -> bytes | None:
    """Read only bounded public loopback endpoints, without proxy or redirects."""
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        with opener.open(url, timeout=2) as response:
            actual_type = str(response.headers.get("Content-Type", "")).split(";", 1)[0].strip().lower()
            if response.status != 200 or actual_type != content_type:
                return None
            content = response.read(limit + 1)
        return content if len(content) <= limit else None
    except (OSError, ValueError, UnicodeError, RecursionError):
        return None


def frontend_digest() -> str | None:
    """The index is public source, not a student record or model configuration."""
    try:
        with (BASE_DIR / "frontend/index.html").open("rb") as source:
            content = source.read(MAX_FRONTEND_BYTES + 1)
        return hashlib.sha256(content).hexdigest() if len(content) <= MAX_FRONTEND_BYTES else None
    except OSError:
        return None


def backend_healthy() -> bool:
    """Do not mistake an arbitrary occupied port or another checkout for ours.

    The root route runs only after FastAPI's initialization completes. Its exact
    public application marker and the served index matching this checkout are
    required together; no diagnostic/student endpoint is queried.
    """
    content = _public_bytes(BACKEND_READY_URL, "application/json", MAX_PUBLIC_JSON_BYTES)
    if content is None:
        return False
    try:
        value = json.loads(content)
    except (ValueError, UnicodeError, RecursionError):
        return False
    if not isinstance(value, dict) or value.get("message") != BACKEND_MESSAGE or value.get("docs") != "/docs":
        return False
    expected = frontend_digest()
    served = _public_bytes(FRONTEND_URL, "text/html", MAX_FRONTEND_BYTES) if expected else None
    return served is not None and hashlib.sha256(served).hexdigest() == expected


def wait_backend(timeout: int = 90, process=None) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if backend_healthy():
            return True
        if process is not None and process.poll() is not None:
            return False
        time.sleep(1)
    return False


def start_backend(python: Path):
    environment = os.environ.copy()
    # Keep the existing Windows numpy/torch workaround local to this service.
    environment["KMP_DUPLICATE_LIB_OK"] = "TRUE"
    environment["PYTHONUTF8"] = "1"
    environment["PYTHONUNBUFFERED"] = "1"
    log_dir = BASE_DIR / "data/runtime-logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    with (log_dir / "desktop-backend.log").open("ab") as output:
        return subprocess.Popen(
            [str(python), "-m", "uvicorn", "api.server:app", "--host", "127.0.0.1", "--port", str(BACKEND_PORT)],
            cwd=str(BASE_DIR), env=environment, stdin=subprocess.DEVNULL,
            stdout=output, stderr=subprocess.STDOUT, creationflags=BACKGROUND_FLAGS,
        )


def ensure_backend(python: Path, timeout: int) -> bool:
    if backend_healthy():
        print("[完成] 已复用本项目的教学服务（8001）。", flush=True)
        return True
    if port_in_use(BACKEND_PORT):
        print("[错误] 8001 被其他服务、其他项目副本或未就绪服务占用；未停止任何进程。", flush=True)
        print("       请确认该端口的服务后重试。", flush=True)
        return False
    if not python.is_file():
        print("[错误] 教学服务的 Python 不存在；请检查 C_EDU_PYTHON 或 --backend-python。", flush=True)
        return False
    try:
        process = start_backend(python)
    except OSError:
        print("[错误] 无法启动教学服务；请检查 Python 环境和本地目录权限。", flush=True)
        return False
    print(f"[等待] 教学服务加载中（最多 {timeout} 秒，后台运行）。", flush=True)
    if wait_backend(timeout, process):
        print("[完成] 教学服务已就绪（8001）。", flush=True)
        return True
    print("[错误] 教学服务未就绪；没有打开错误的页面，也没有停止现有服务。", flush=True)
    print("       可在本机查看 data/runtime-logs/desktop-backend.log；不要公开其中的教育数据。", flush=True)
    return False


def ensure_avatar(root: Path, timeout: int) -> bool:
    if avatar_launcher.healthy():
        print("[完成] 已复用本地数字人服务（8010）。", flush=True)
        return True
    if port_in_use(8010):
        print("[警告] 8010 被不兼容或未就绪的服务占用；未停止任何进程。", flush=True)
        return False
    print(f"[等待] 本地数字人模型加载中（最多 {timeout} 秒）；不会启用麦克风或生成讲解。", flush=True)
    try:
        # The existing launcher alone selects the isolated worker Python and
        # validates prepared assets. This helper receives no inherited API keys.
        process = subprocess.Popen(
            [sys.executable, str(BASE_DIR / "local_avatar_runtime/start.py"),
             "--root", str(root), "--timeout", str(timeout)],
            cwd=str(BASE_DIR), env=avatar_launcher.runtime_environment(root),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=BACKGROUND_FLAGS,
        )
    except OSError:
        print("[警告] 无法启动本地数字人；原配置和素材未改动。", flush=True)
        return False
    deadline = time.monotonic() + timeout + 10
    notice = time.monotonic() + 20
    while time.monotonic() < deadline:
        if avatar_launcher.healthy():
            print("[完成] 本地数字人服务已就绪（8010）。", flush=True)
            return True
        if process.poll() is not None:
            # Its final poll may race with the health response. Never interpret
            # an exit code alone as proof that the actual worker is ready.
            ready = avatar_launcher.healthy()
            if ready:
                print("[完成] 本地数字人服务已就绪（8010）。", flush=True)
            return ready
        if time.monotonic() >= notice:
            print("[等待] 数字人仍在加载，请稍候；首次加载可能较慢。", flush=True)
            notice = time.monotonic() + 20
        time.sleep(1)
    # Only our bounded helper is terminated. Its separate worker is intentionally
    # left loading, just as in the existing private launcher; no port owner kill.
    if process.poll() is None:
        process.terminate()
    return avatar_launcher.healthy()


def frontend_url() -> str:
    digest = frontend_digest()
    return f"{FRONTEND_URL}?launch={digest[:12]}" if digest else FRONTEND_URL


def _seconds(value: str) -> int:
    seconds = int(value)
    if not 1 <= seconds <= 600:
        raise argparse.ArgumentTypeError("等待时间须为 1–600 秒。")
    return seconds


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="一键启动本机教学系统，默认使用文字答疑，不调用付费模型。")
    parser.add_argument("--backend-python", type=Path, default=Path(os.environ.get("C_EDU_PYTHON") or sys.executable))
    parser.add_argument("--backend-timeout", type=_seconds, default=90)
    parser.add_argument("--with-avatar", action="store_true", help="同时启动可选的本地数字人服务。")
    parser.add_argument("--avatar-root", type=Path, default=Path("D:/数字人"))
    parser.add_argument("--avatar-timeout", type=_seconds, default=180)
    parser.add_argument("--no-browser", action="store_true", help="只启动和检查服务，不打开浏览器。")
    args = parser.parse_args(argv)
    print("C语言教育系统 · 答卷纠错与文字答疑", flush=True)
    if not ensure_backend(args.backend_python.resolve(), args.backend_timeout):
        return 1
    avatar_ready = None
    if args.with_avatar:
        avatar_ready = ensure_avatar(args.avatar_root.resolve(), args.avatar_timeout)
        if not avatar_ready:
            print("[警告] 数字人尚未就绪：仍可使用批改、文字解析和课堂阅读。", flush=True)
            print("       稍后使用 --with-avatar 重试；它会安全复用已就绪服务，不修改个人形象或声音。", flush=True)
    url = frontend_url()
    if not args.no_browser:
        try:
            opened = webbrowser.open(url)
        except (OSError, webbrowser.Error):
            opened = False
        if not opened:
            print("[提示] 无法自动打开浏览器，请手动访问下方地址。", flush=True)
    print(f"[页面] {url}", flush=True)
    print("后台服务会继续运行；关闭本启动窗口不会停止课堂。", flush=True)
    if avatar_ready:
        print("[完成] 教学系统和本地数字人都已就绪。", flush=True)
    elif avatar_ready is None:
        print("[完成] 教学服务已就绪，可以使用答卷纠错和文字答疑。", flush=True)
    return 2 if avatar_ready is False else 0


if __name__ == "__main__":
    raise SystemExit(main())
