"""Bring up the whole local profile in one foreground command.

Starts, in order, waiting on each health check before the next:

  1. API + pipeline (uvicorn, :8000) — owns the bus consumer
  2. Dashboard static server        (:3000)

Failures are specific, never "startup failed": each wait reports what it was
waiting for, how long it waited, and the command to inspect it.

    python scripts/dev.py
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from services.config import get_settings  # noqa: E402

PROCS: list[tuple[str, subprocess.Popen]] = []
LOG_DIR = REPO / "logs"


def _spawn(name: str, args: list[str], env: dict) -> subprocess.Popen:
    LOG_DIR.mkdir(exist_ok=True)
    log_path = LOG_DIR / f"{name}.log"
    handle = log_path.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        args, cwd=str(REPO), env=env, stdout=handle, stderr=subprocess.STDOUT
    )
    PROCS.append((name, proc))
    print(f"  started {name:<10} pid={proc.pid:<7} log: {log_path.relative_to(REPO)}")
    return proc


def _tail(name: str, lines: int = 6) -> str:
    path = LOG_DIR / f"{name}.log"
    if not path.exists():
        return "(no log)"
    content = path.read_text(encoding="utf-8", errors="replace").strip().splitlines()
    return "\n      ".join(content[-lines:]) if content else "(log is empty)"


def _wait_http(name: str, url: str, timeout_s: float, proc: subprocess.Popen) -> bool:
    """Poll a URL until it answers, the process dies, or we run out of patience."""
    started = time.monotonic()
    while time.monotonic() - started < timeout_s:
        if proc.poll() is not None:
            print(
                f"\nERROR: {name} exited early with code {proc.returncode} before "
                f"becoming healthy.\n  last log lines:\n      {_tail(name)}"
            )
            return False
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                if response.status < 500:
                    elapsed = time.monotonic() - started
                    print(f"  {name:<10} healthy in {elapsed:4.1f}s  ({url})")
                    return True
        except (urllib.error.URLError, OSError, TimeoutError):
            pass
        time.sleep(0.4)

    print(
        f"\nERROR: {name} did not report healthy within {timeout_s:.0f}s at {url}.\n"
        f"  last log lines:\n      {_tail(name)}\n"
        f"  inspect with: type logs\\{name}.log   (or: tail -f logs/{name}.log)"
    )
    return False


def _shutdown(*_args) -> None:
    print("\nshutting down…")
    for name, proc in reversed(PROCS):
        if proc.poll() is None:
            proc.terminate()
    deadline = time.monotonic() + 6
    for name, proc in reversed(PROCS):
        remaining = max(deadline - time.monotonic(), 0.5)
        try:
            proc.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            print(f"  {name} did not stop; killing")
            proc.kill()
    print("stopped.")


def main() -> int:
    settings = get_settings()
    env = {**os.environ, "PYTHONPATH": str(REPO), "PYTHONUNBUFFERED": "1"}
    py = sys.executable

    print("=" * 74)
    print("  make dev — local profile")
    print("=" * 74)
    for k, v in settings.adapter_summary().items():
        print(f"  {k:<14}= {v}")
    print()

    replay_dir = REPO / "data" / "replay"
    if not list(replay_dir.glob("*.csv")):
        print(
            f"ERROR: no replay data in {replay_dir}.\n"
            f"  run: python -m services.ingest.fetch_history "
            f"--symbols AAPL,MSFT,NVDA --interval 5m --period 5d"
        )
        return 2

    signal.signal(signal.SIGINT, _shutdown)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _shutdown)

    api = _spawn(
        "api",
        [py, "-m", "uvicorn", "services.api.asgi:app",
         "--host", settings.api_host, "--port", str(settings.api_port), "--log-level", "info"],
        env,
    )
    if not _wait_http("api", f"http://{settings.api_host}:{settings.api_port}/health", 60, api):
        _shutdown()
        return 1

    web = _spawn(
        "web",
        [py, "-m", "http.server", str(settings.web_port), "--directory", "web",
         "--bind", settings.api_host],
        env,
    )
    if not _wait_http("web", f"http://{settings.api_host}:{settings.web_port}/", 30, web):
        _shutdown()
        return 1

    print()
    print("=" * 74)
    print(f"  {'DASHBOARD':<14} http://{settings.api_host}:{settings.web_port}")
    print(f"  {'API':<14} http://{settings.api_host}:{settings.api_port}")
    print(f"  {'health':<14} http://{settings.api_host}:{settings.api_port}/health")
    print(f"  {'metrics':<14} http://{settings.api_host}:{settings.api_port}/metrics")
    print(f"  {'openapi':<14} http://{settings.api_host}:{settings.api_port}/docs")
    print("=" * 74)
    print("\n  The board is empty until ticks arrive. In another terminal run:")
    print("    make demo")
    print("  or a bare replay:")
    print("    python -m services.ingest.replay --symbols AAPL,MSFT,NVDA --speed 120")
    print("\n  Ctrl+C to stop.\n")

    try:
        while True:
            for name, proc in PROCS:
                if proc.poll() is not None:
                    print(
                        f"\nERROR: {name} exited unexpectedly (code {proc.returncode}).\n"
                        f"  last log lines:\n      {_tail(name)}"
                    )
                    _shutdown()
                    return 1
            time.sleep(1.0)
    except KeyboardInterrupt:
        _shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
