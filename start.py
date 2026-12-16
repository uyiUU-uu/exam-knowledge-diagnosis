"""一键启动本地教学后端与前端工作台。

用法：python start.py 或双击 start.bat。
启动器不请求模型、不训练、不改动任何私人配置。
退出码：0 表示服务就绪；1 表示后端不可用。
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

from api import API_MESSAGE, SOFTWARE_NAME, SOFTWARE_VERSION

BASE_DIR = Path(__file__).resolve().parent
BACKEND_PORT = 8001
BACKEND_READY_URL = f"http://127.0.0.1:{BACKEND_PORT}/"
FRONTEND_URL = f"http://127.0.0.1:{BACKEND_PORT}/frontend/index.html"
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
    """只读取受限的本地回环公开接口，不走代理、不跟随重定向。"""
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
    """首页属于公开静态资源，不包含学生记录或模型配置。"""
    try:
        with (BASE_DIR / "frontend/index.html").open("rb") as source:
            content = source.read(MAX_FRONTEND_BYTES + 1)
        return hashlib.sha256(content).hexdigest() if len(content) <= MAX_FRONTEND_BYTES else None
    except OSError:
        return None


def backend_healthy() -> bool:
    """不要把任意被占用的端口或别的仓库误判为本服务，以根路由特征确认。"""
    content = _public_bytes(BACKEND_READY_URL, "application/json", MAX_PUBLIC_JSON_BYTES)
    if content is None:
        return False
    try:
        value = json.loads(content)
    except (ValueError, UnicodeError, RecursionError):
        return False
    if (not isinstance(value, dict) or value.get("message") != API_MESSAGE
            or value.get("version") != SOFTWARE_VERSION or value.get("docs") != "/docs"):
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
    # 把 Windows 下 numpy/torch 的库冲突规避限定在本服务内。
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
        print(f"[完成] 已复用本项目的教学服务（端口 {BACKEND_PORT}）。", flush=True)
        return True
    if port_in_use(BACKEND_PORT):
        print(f"[错误] {BACKEND_PORT} 被其他服务、其他项目副本或未就绪服务占用；未停止任何进程。", flush=True)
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
    print(f"[等待] 教学服务加载中（最多 {timeout} 秒，后台进程 PID {process.pid}）。", flush=True)
    if wait_backend(timeout, process):
        print(f"[完成] 教学服务已就绪（端口 {BACKEND_PORT}）。", flush=True)
        return True
    print("[错误] 教学服务未就绪；没有打开错误的页面，也没有停止现有服务。", flush=True)
    print("       可在本机查看 data/runtime-logs/desktop-backend.log；不要公开其中的教育数据。", flush=True)
    return False


def frontend_url() -> str:
    digest = frontend_digest()
    return f"{FRONTEND_URL}?launch={digest[:12]}" if digest else FRONTEND_URL


def _seconds(value: str) -> int:
    seconds = int(value)
    if not 1 <= seconds <= 600:
        raise argparse.ArgumentTypeError("等待时间须为 1–600 秒。")
    return seconds


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=f"启动 {SOFTWARE_NAME} {SOFTWARE_VERSION}")
    parser.add_argument("--backend-python", type=Path, default=Path(os.environ.get("C_EDU_PYTHON") or sys.executable))
    parser.add_argument("--backend-timeout", type=_seconds, default=90)
    parser.add_argument("--no-browser", action="store_true", help="只启动和检查服务，不打开浏览器。")
    args = parser.parse_args(argv)
    print(f"{SOFTWARE_NAME} {SOFTWARE_VERSION}", flush=True)
    if not (BASE_DIR / "data/users.json").is_file():
        print("[提示] 首次使用请先创建管理员：python tools/create_admin.py --user-id admin", flush=True)
        print("       若在服务启动后新增或修改 .env，请重启服务以加载配置。", flush=True)
    if not ensure_backend(args.backend_python.resolve(), args.backend_timeout):
        return 1
    url = frontend_url()
    if not args.no_browser:
        try:
            opened = webbrowser.open(url)
        except (OSError, webbrowser.Error):
            opened = False
        if not opened:
            print("[提示] 无法自动打开浏览器，请手动访问下方地址。", flush=True)
    print(f"[页面] {url}", flush=True)
    print("后台服务会继续运行；关闭本启动窗口不会停止服务。", flush=True)
    print("[完成] 页面已就绪。首次使用时，请等待后台训练完成后再查看诊断。", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
