"""E2MC launcher: starts the FastAPI backend and the Next.js frontend together.

Usage:
    python launcher.py [--dev] [--no-browser]

A production build is required for ``next start``. When it is missing or
incomplete, the launcher runs ``next build`` from the ``web`` directory
before starting any process. If the build fails, startup is aborted before
the backend is launched so no orphaned process is left behind.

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


def frontend_ready() -> bool:
    try:
        with urllib.request.urlopen(FRONTEND_URL, timeout=1) as response:
            return response.status < 400
    except Exception:  # noqa: BLE001 - any failure means "not ready"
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


def valid_production_build(web_dir: Path) -> bool:
    """Return True only for a build that ``next start`` can actually serve.

    The mere presence of ``.next`` is not enough: a development build also
    creates that directory. Next.js writes ``BUILD_ID`` and the production
    ``server`` tree only for a completed production build.
    """
    build_dir = web_dir / ".next"
    build_id = build_dir / "BUILD_ID"
    try:
        if not build_id.is_file() or not build_id.read_text(encoding="utf-8").strip():
            return False
    except OSError:
        return False
    return (build_dir / "server").is_dir()


def ensure_frontend_build(web_dir: Path, node: str, next_bin: Path, env: dict) -> bool:
    if valid_production_build(web_dir):
        print("  build   : reusing existing production build")
        return True

    print("  build   : production build missing or incomplete; running 'next build'…")
    try:
        result = subprocess.run(
            [node, str(next_bin), "build"],
            cwd=str(web_dir),
            env=env,
        )
    except KeyboardInterrupt:
        print("\nBuild interrupted. Stopping E2MC.")
        return False
    except OSError as exc:
        print(f"\nFrontend build could not start: {exc}")
        return False

    if result.returncode != 0:
        print(f"\nFrontend build failed (exit {result.returncode}). Aborting E2MC startup.")
        print("Fix the build errors shown above, then run E2MC again.")
        return False
    if not valid_production_build(web_dir):
        print(
            "\nFrontend build finished but did not produce a usable production build. "
            "Aborting E2MC startup."
        )
        return False
    return True


def stop_process(proc: subprocess.Popen | None) -> None:
    """Terminate a child and its descendants, then reap it.

    ``taskkill /T`` is scoped to the child PID, so unrelated processes are
    never touched. On POSIX, fall back to terminate/kill.
    """
    if proc is None or proc.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=15,
            )
        except Exception:  # noqa: BLE001 - fall back to Popen.terminate()
            pass
    if proc.poll() is None:
        try:
            proc.terminate()
        except Exception:  # noqa: BLE001
            pass
    try:
        proc.wait(timeout=10)
    except Exception:  # noqa: BLE001 - force kill as last resort
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass
        try:
            proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            pass


def wait_for_app_ready(backend, frontend, timeout: float) -> int | None:
    """Wait until both services respond, failing fast if either exits.

    Returns ``None`` when ready, otherwise the exit code (or ``1``) to
    return from ``main``. Readiness is an HTTP check, not just an open
    port, so a process that starts but serves errors is not called ready.
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        for name, proc in (("backend", backend), ("frontend", frontend)):
            code = proc.poll()
            if code is not None:
                print(f"\n{name} exited with code {code}. Stopping E2MC.")
                return code if code else 1
        if backend_healthy() and frontend_ready():
            return None
        time.sleep(0.4)
    print(
        "\nE2MC did not become ready in time "
        f"(backend {'ready' if backend_healthy() else 'not ready'}, "
        f"frontend {'ready' if frontend_ready() else 'not ready'}). Stopping E2MC."
    )
    return 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Start E2MC (backend + frontend).")
    parser.add_argument("--dev", action="store_true", help="Force Next.js development mode.")
    parser.add_argument("--no-browser", action="store_true", help="Do not open the browser.")
    args = parser.parse_args(argv)

    # Keep launcher status lines visible even when stdout is redirected to a
    # file or pipe (block buffering would otherwise hide them until exit).
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(line_buffering=True)
        except Exception:  # noqa: BLE001 - not every stream type supports it
            pass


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

    print("E2MC starting")
    if args.dev:
        mode = "dev"
    else:
        if not ensure_frontend_build(web_dir, node, next_bin, env):
            return 1
        mode = "start"
    print(f"  backend : http://127.0.0.1:{BACKEND_PORT} (uvicorn, single process)")
    print(f"  frontend: {FRONTEND_URL} (next {mode})")
    print("Press Ctrl+C to stop both.\n")

    backend = None
    frontend = None
    try:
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

        readiness = wait_for_app_ready(backend, frontend, timeout=180)
        if readiness is not None:
            return readiness
        if not args.no_browser:
            webbrowser.open(FRONTEND_URL)

        while True:
            for name, proc in (("backend", backend), ("frontend", frontend)):
                code = proc.poll()
                if code is not None:
                    print(f"\n{name} exited with code {code}. Stopping E2MC.")
                    return code if code else 1
            time.sleep(0.5)
    except OSError as exc:
        print(f"\nFailed to start E2MC: {exc}")
        return 1
    except KeyboardInterrupt:
        print("\nStopping E2MC…")
        return 0
    finally:
        stop_process(frontend)
        stop_process(backend)


if __name__ == "__main__":
    sys.exit(main())
