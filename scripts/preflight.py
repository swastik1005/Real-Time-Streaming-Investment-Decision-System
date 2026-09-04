"""Report every dependency, which adapter it selects, and what to install.

Exits 0 if *any* working configuration exists — the point is that a machine
with nothing but Python can still run the whole system, and this says so rather
than listing failures.

    python scripts/preflight.py
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import socket
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

OK, WARN, BAD = "  ok  ", " warn ", " miss "


def _mod(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def _port_open(host: str, port: int, timeout: float = 0.8) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def main() -> int:
    print("=" * 74)
    print("  PREFLIGHT — what is available, and which adapter it selects")
    print("=" * 74)

    rows: list[tuple[str, str, str, str]] = []

    # --- required ---------------------------------------------------- #
    py_ok = sys.version_info >= (3, 11)
    rows.append(
        ("python", OK if py_ok else BAD, f"{sys.version.split()[0]}",
         "" if py_ok else "Python 3.11+ required")
    )

    core = {
        "pydantic": "typed boundaries",
        "fastapi": "API",
        "uvicorn": "API server",
        "river": "online HAT model",
        "scipy": "KS test",
        "numpy": "numerics",
        "pandas": "CSV handling",
        "yfinance": "history fetch",
        "matplotlib": "charts in the PDF",
        "reportlab": "PDF generation",
        "montydb": "local document store",
    }
    missing_core = []
    for mod, why in core.items():
        present = _mod(mod)
        if not present:
            missing_core.append(mod)
        rows.append((mod, OK if present else BAD, why, "" if present else "pip install " + mod))

    # --- optional, richer paths -------------------------------------- #
    print()
    node = shutil.which("node")
    docker = shutil.which("docker")
    mongod = shutil.which("mongod")
    java = shutil.which("java")
    kafka_up = _port_open("localhost", 9092)
    mongo_up = _port_open("localhost", 27017)

    optional = [
        ("docker", OK if docker else WARN, "full compose profile",
         "" if docker else "optional — the local profile needs no containers"),
        ("java (JDK 11+)", OK if java else WARN, "native Kafka via scripts/dev/kafka_local.sh",
         "" if java else "optional — the local bus needs no JVM"),
        ("kafka :9092", OK if kafka_up else WARN, "EVENT_BUS=kafka",
         "" if kafka_up else "not running — falling back to the local log bus"),
        ("mongod :27017", OK if mongo_up else WARN, "DOCUMENT_DB=mongo",
         "" if mongo_up else "not running — falling back to montydb on disk"),
        ("node/npm", OK if node else WARN, "Next.js dashboard variant",
         "" if node else "not installed — the served dashboard needs no build step"),
    ]

    print(f"  {'component':<22}{'status':<8}{'used for':<38}note")
    print("  " + "-" * 70)
    for name, status, why, note in rows:
        print(f"  {name:<22}[{status}] {why:<36}{note}")
    print()
    for name, status, why, note in optional:
        print(f"  {name:<22}[{status}] {why:<36}{note}")

    # --- resolved configuration -------------------------------------- #
    print()
    print("-" * 74)
    os.environ.setdefault("RUNTIME_PROFILE", "local")
    try:
        from services.config import get_settings

        s = get_settings(refresh=True)
        print("  RESOLVED CONFIGURATION")
        for k, v in s.adapter_summary().items():
            print(f"    {k:<16}= {v}")
        print(f"    {'bus root':<16}= {s.bus_root}")
        print(f"    {'store root':<16}= {s.store_root}")
        print(f"    {'api':<16}= http://{s.api_host}:{s.api_port}")
        print(f"    {'dashboard':<16}= http://{s.api_host}:{s.web_port}")
        print(f"    {'market source':<16}= {s.market_source.value}"
              + ("  (LIVE)" if s.market_source.value != "replay" else "  (historical CSV)"))
        if s.market_source.value != "replay":
            print(f"    {'bar size':<16}= {s.bar_seconds:.0f}s")

        configured = s.configured_llm_keys()
        if configured:
            print(f"    {'llm chain':<16}= {' -> '.join(configured)}")
        if s.llm_provider.value == "offline":
            print()
            print("    NOTE: LLM_PROVIDER=offline is a MOCK -- narrative text is")
            print("          extractive, not generated. For real generation on a")
            print("          FREE tier:")
            print("            1. get a key at https://console.groq.com/keys")
            print("            2. put GROQ_API_KEY=... in .env")
            print("            3. set LLM_PROVIDER=groq")
            if configured:
                print()
                print(f"          Keys ARE present for: {', '.join(configured)}.")
                print("          Set LLM_PROVIDER to one of them to use it.")
    except Exception as exc:  # noqa: BLE001
        print(f"  could not resolve configuration: {exc}")
        return 1

    # --- data -------------------------------------------------------- #
    print()
    replay = REPO / "data" / "replay"
    csvs = sorted(replay.glob("*.csv")) if replay.exists() else []
    if csvs:
        print(f"  replay data: {len(csvs)} symbol file(s) in {replay}")
    else:
        print(f"  replay data: NONE in {replay}")
        print("    run: python -m services.ingest.fetch_history --symbols AAPL,MSFT --interval 5m --period 5d")

    print()
    print("=" * 74)
    if missing_core:
        print(f"  BLOCKED — missing required package(s): {', '.join(missing_core)}")
        print("  Run: make setup")
        print("=" * 74)
        return 1

    print("  READY — the local profile can run with no Docker, no JVM, no Node.")
    print("  Live market data needs no key either: MARKET_SOURCE=yahoo_ws")
    print("  Next: make dev      (bus + pipeline + API + dashboard)")
    print("        make demo     (scripted end-to-end run)")
    print("=" * 74)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
