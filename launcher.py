"""E2MC launcher: starts the FastAPI backend and the Next.js frontend together.

Usage:
    python launcher.py [--dev] [--no-browser]

Double-click E2MC.cmd (or E2MC.exe) on Windows for the same behavior.
"""

from __future__ import annotations

import argparse
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

BACKEND_PORT = 8000
FRONTEND_PORT = 3000
BACKEND_HEALTH = f"http://127.0.0.1:{BACKEND_PORT}/api/health"
FRONTEND_URL = f"http://localhost:{FRONTEND_PORT}"


def repo_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def backend_healthy() -> bool:
    try:
        with urllib.request.urlopen(BACKEND_HEALTH, timeout=1) as response:
            return response.status == 200
    except Exception:  # noqa: BLE001 - any failure means "not healthy"
        return False


def wait_for(condition, timeout: float, interval: float = 0.3) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if condition():
            return True
        time.sleep(interval)
    return False


def venv_python(root: Path) -> Path | None:
    for rel in (Path("Scripts") / "python.exe", Path("bin") / "python"):
        candidate = root / ".venv" / rel
        if candidate.exists():
            return candidate
    return None


def ffmpeg_bin_dir(root: Path) -> Path | None:
    patterns = [
        root / ".venv" / "Lib" / "site-packages" / "static_ffmpeg" / "bin" / "*",
        root / ".venv" / "lib" / "python*" / "site-packages" / "static_ffmpeg" / "bin" / "*",
    ]
    for pattern in patterns:
        for candidate in pattern.parent.glob(pattern.name):
            if candidate.is_dir() and any(candidate.glob("ffmpeg*")):
                return candidate
    return None


def build_env(root: Path) -> dict:
    env = dict(os.environ)
    bin_dir = ffmpeg_bin_dir(root)
    if bin_dir is not None:
        env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    return env


def find_next_bin(web_dir: Path) -> Path | None:
    candidate = web_dir / "node_modules" / "next" / "dist" / "bin" / "next"
    return candidate if candidate.exists() else None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Start E2MC (backend + frontend).")
    parser.add_argument("--dev", action="store_true", help="Force Next.js development mode.")
    parser.add_argument("--no-browser", action="store_true", help="Do not open the browser.")
    args = parser.parse_args(argv)

    root = repo_root()
    web_dir = root / "web"

    if port_open(BACKEND_PORT) or port_open(FRONTEND_PORT):
        if backend_healthy() and port_open(FRONTEND_PORT):
            print(f"E2MC is already running. Opening {FRONTEND_URL}")
            if not args.no_browser:
                webbrowser.open(FRONTEND_URL)
            return 0
        print(
            f"Cannot start: port {BACKEND_PORT} or {FRONTEND_PORT} is already in use "
            "by another process."
        )
        return 1

    python = venv_python(root)
    if python is None:
        print(
            "Cannot start: .venv was not found. Create it with:\n"
            "  py -3.11 -m venv .venv\n"
            "  .venv\\Scripts\\python.exe -m pip install -r requirements.txt"
        )
        return 1

    node = shutil.which("node")
    next_bin = find_next_bin(web_dir)
    if node is None or next_bin is None:
        print(
            "Cannot start: Node.js or web dependencies are missing.\n"
            "  Install Node.js, then run: cd web && npm install"
        )
        return 1

    env = build_env(root)

    mode = "dev" if args.dev or not (web_dir / ".next").is_dir() else "start"
    print("E2MC starting")
    print(f"  backend : http://127.0.0.1:{BACKEND_PORT} (uvicorn, single process)")
    print(f"  frontend: {FRONTEND_URL} (next {mode})")
    print("Press Ctrl+C to stop both.\n")

    backend = subprocess.Popen(
        [str(python), "-m", "uvicorn", "api.app.main:app", "--host", "127.0.0.1", "--port", str(BACKEND_PORT)],
        cwd=str(root),
        env=env,
    )
    frontend = subprocess.Popen(
        [node, str(next_bin), mode],
        cwd=str(web_dir),
        env=env,
    )

    try:
        if wait_for(lambda: port_open(FRONTEND_PORT), timeout=180):
            if not args.no_browser:
                webbrowser.open(FRONTEND_URL)
        else:
            print("Frontend did not become ready in time.")
        while True:
            for name, proc in (("backend", backend), ("frontend", frontend)):
                code = proc.poll()
                if code is not None:
                    print(f"\n{name} exited with code {code}. Stopping E2MC.")
                    return code
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\nStopping E2MC…")
        return 0
    finally:
        for proc in (frontend, backend):
            if proc.poll() is None:
                proc.terminate()
        for proc in (frontend, backend):
            try:
                proc.wait(timeout=10)
            except Exception:  # noqa: BLE001 - force kill as last resort
                proc.kill()


if __name__ == "__main__":
    sys.exit(main())
