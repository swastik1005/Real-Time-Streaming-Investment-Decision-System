"""Scripted end-to-end run against a live `make dev`.

Drives every stage and prints a numbered transcript saying what happened and
where each artifact landed. Exits non-zero if any stage produces nothing, so a
silently empty demo fails loudly instead of looking successful.

    python scripts/demo.py                 # full run
    python scripts/demo.py --speed 400     # faster replay
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from services.config import get_settings  # noqa: E402

STEP = 0
FAILURES: list[str] = []


def step(title: str) -> None:
    global STEP
    STEP += 1
    print(f"\n{'=' * 74}\n  {STEP}. {title}\n{'=' * 74}")


def fail(msg: str) -> None:
    FAILURES.append(msg)
    print(f"  FAIL: {msg}")


def api_get(base: str, path: str, timeout: float = 20.0):
    with urllib.request.urlopen(base + path, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def api_post(base: str, path: str, timeout: float = 180.0):
    req = urllib.request.Request(base + path, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--symbols", default="AAPL,MSFT,NVDA,GOOGL,AMZN")
    parser.add_argument("--drift-symbol", default="AAPL")
    parser.add_argument("--speed", type=float, default=400.0)
    parser.add_argument("--max-gap", type=float, default=0.02)
    parser.add_argument("--analyze", default="AAPL")
    args = parser.parse_args()

    settings = get_settings()
    base = f"http://{settings.api_host}:{settings.api_port}"
    py = sys.executable

    print("=" * 74)
    print("  make demo — end-to-end run")
    print("=" * 74)
    print(f"  API      : {base}")
    print(f"  dashboard: http://{settings.api_host}:{settings.web_port}")
    print(f"  adapters : {settings.adapter_summary()}")

    # ---------------------------------------------------------------- #
    step("Check the API is up")
    try:
        health = api_get(base, "/health", timeout=5)
        print(f"  status={health['status']}  bus={health['bus']['adapter']}  "
              f"store={health['store']['engine']}  llm={health['llm']['provider']}")
        if health["llm"]["is_mock"]:
            print("  NOTE: LLM is in offline mock mode — narrative text is extractive.")
    except Exception as exc:  # noqa: BLE001
        print(f"  FAIL: API not reachable at {base} ({exc})")
        print("  Start it first:  make dev")
        return 2

    # ---------------------------------------------------------------- #
    step("Build the universe (Initial Selector)")
    result = subprocess.run(
        [py, "-m", "services.selector.run"],
        cwd=str(REPO), capture_output=True, text=True,
    )
    tail = [ln for ln in result.stdout.splitlines() if ln.strip()][-14:]
    print("\n".join("  " + ln for ln in tail))
    if result.returncode != 0:
        fail(f"selector exited {result.returncode}: {result.stderr.strip()[:400]}")
    else:
        try:
            universe = api_get(base, "/universe")
            print(f"\n  universe {universe['universe_id']}: "
                  f"{len(universe['symbols'])} symbols from "
                  f"{universe['source_count']:,} SEC-listed companies")
        except Exception as exc:  # noqa: BLE001
            fail(f"universe not readable from the API: {exc}")

    # ---------------------------------------------------------------- #
    step("Ingest real filings and news (for grounding)")
    ing = subprocess.run(
        [py, "-m", "services.ingest.documents", "--symbols", args.symbols, "--limit", "8"],
        cwd=str(REPO), capture_output=True, text=True,
    )
    for ln in ing.stdout.splitlines()[-3:]:
        if ln.strip():
            print("  " + ln)
    if ing.returncode != 0:
        print(f"  WARNING: document ingestion failed ({ing.stderr.strip()[:200]}).")
        print("  The interpretability path will mark alerts unexplained, which is")
        print("  the designed behaviour when nothing can be cited.")

    # ---------------------------------------------------------------- #
    step(f"Replay with an injected regime shift on {args.drift_symbol}")
    cmd = [
        py, "-m", "services.ingest.replay",
        "--symbols", args.symbols,
        "--speed", str(args.speed),
        "--max-gap", str(args.max_gap),
        "--inject-out-of-order", "0.05",
        "--inject-late", "0.02",
        "--inject-drift", f"{args.drift_symbol}:0.55",
    ]
    print("  " + " ".join(cmd[2:]) + "\n")
    replay = subprocess.run(cmd, cwd=str(REPO), capture_output=True, text=True)
    for ln in replay.stdout.splitlines():
        if ln.strip():
            print("  " + ln)
    if replay.returncode != 0:
        fail(f"replay exited {replay.returncode}: {replay.stderr.strip()[:400]}")

    # ---------------------------------------------------------------- #
    step("Wait for the pipeline to drain the bus")
    previous, stable = -1, 0
    for _ in range(90):
        time.sleep(1.0)
        try:
            p = api_get(base, "/health/pipeline")
        except Exception:  # noqa: BLE001
            continue
        processed = p["residuals_emitted"]
        stable = stable + 1 if processed == previous else 0
        previous = processed
        print(f"\r  residuals={processed:<7} late={p['late_events_total']:<5} "
              f"dropped={p['dropped_events_total']:<5} queue={p['alert_queue_depth']}",
              end="", flush=True)
        if stable >= 4 and processed > 0:
            break
    print()

    pipeline = api_get(base, "/health/pipeline")
    print(f"\n  ingest rate      : {pipeline['ingest_rate']:.1f}/s"
          if pipeline["ingest_rate"] else "  ingest rate      : —")
    print(f"  residuals        : {pipeline['residuals_emitted']:,}")
    print(f"  late events      : {pipeline['late_events_total']:,}")
    print(f"  dropped events   : {pipeline['dropped_events_total']:,}")
    print(f"  stage latency    : "
          + (f"{pipeline['stage_latency_ms']:.1f} ms" if pipeline["stage_latency_ms"] is not None else "—"))

    if pipeline["residuals_emitted"] == 0:
        fail("no residuals were produced — the model never warmed up")
    if pipeline["dropped_events_total"] > 0:
        fail(f"{pipeline['dropped_events_total']} events dropped (data loss)")

    # ---------------------------------------------------------------- #
    step("Leaderboard")
    board = api_get(base, "/leaderboard?basis=trend")
    if not board:
        fail("leaderboard is empty")
    else:
        print(f"  {'symbol':<8}{'last':>10}{'rsi':>8}{'vol':>10}{'residual':>12}{'drift':>9}")
        print("  " + "-" * 57)
        for row in board[:8]:
            f = lambda v, d=2: "—" if v is None else f"{v:.{d}f}"
            print(f"  {row['symbol']:<8}{f(row['last']):>10}{f(row['rsi'],1):>8}"
                  f"{f(row['realised_vol'],5):>10}{f(row['residual'],5):>12}"
                  f"{row['drift_state']:>9}")
        print(f"\n  {len(board)} symbol(s) tracked")

    # ---------------------------------------------------------------- #
    step("Drift alerts")
    alerts = api_get(base, "/alerts?limit=20")
    if not alerts:
        fail(
            "no drift alert fired — the injected regime shift was not detected. "
            "Check DRIFT_WINDOW_SIZE against the residual count per symbol."
        )
    else:
        for a in alerts[:5]:
            print(f"  {a['symbol']:<7} severity={a['severity']:<9} kl={a['kl']:.4f} "
                  f"ks={a['ks_stat']:.3f} p={a['p_value']:.2e}  status={a['status']}")
        print(f"\n  {len(alerts)} alert(s); injected symbol was {args.drift_symbol}")
        if not any(a["symbol"] == args.drift_symbol for a in alerts):
            fail(f"alerts fired but none on the injected symbol {args.drift_symbol}")

    # ---------------------------------------------------------------- #
    step("Explain a drift alert (interpretability path)")
    if alerts:
        target = next((a for a in alerts if a["symbol"] == args.drift_symbol), alerts[0])
        try:
            explained = api_post(base, f"/alerts/{target['alert_id']}/explain")
            print(f"  status: {explained['status']}")
            if explained.get("justification"):
                j = explained["justification"]
                print(f"  cited {len(j['sources'])} document(s): "
                      f"{', '.join(s['doc_id'] for s in j['sources'][:4])}")
                print(f"\n  {j['text'][:400]}")
            else:
                print("  marked UNEXPLAINED — no documents were retrievable for this")
                print("  symbol, so no ungrounded narrative was produced. This is the")
                print("  designed behaviour, not a failure: ingest filings/news to")
                print("  give the interpretability layer something to cite.")
        except Exception as exc:  # noqa: BLE001
            fail(f"explain failed: {exc}")
    else:
        print("  skipped — no alert to explain")

    # ---------------------------------------------------------------- #
    step(f"Multi-agent analysis for {args.analyze}")
    try:
        run = api_post(base, f"/analysis/run?symbol={args.analyze}")
        print(f"  run {run['run_id']} in {run['duration_ms']:.0f} ms"
              f"{'  (DEGRADED)' if run['degraded'] else ''}")
        print(f"\n  {'agent':<14}{'status':<14}{'ms':>8}")
        print("  " + "-" * 36)
        for s in run["spans"]:
            print(f"  {s['agent']:<14}{s['status']:<14}{s['duration_ms']:>8.0f}")

        report = run["report"]
        total = sum(h["weight"] for h in report["allocations"])
        print(f"\n  allocations: {len(report['allocations'])} holdings, "
              f"weights sum to {total:.4f}")
        print(f"  drift events in report: {len(report['drift_events'])}")
        print(f"  sources cited: {len(report['sources'])}")
        print(f"\n  executive summary:\n    {report['executive_summary'][:400]}")

        if abs(total - 1.0) > 1e-6 and report["allocations"]:
            fail(f"allocations sum to {total}, not 1.0")
    except Exception as exc:  # noqa: BLE001
        fail(f"analysis failed: {exc}")
        run = None

    # ---------------------------------------------------------------- #
    step("PDF report")
    if run:
        pdf_path = settings.out_dir / run["pdf"]
        if pdf_path.exists():
            size = pdf_path.stat().st_size
            print(f"  {pdf_path}  ({size:,} bytes)")
            print(f"  download: {base}{run['pdf_url']}")
            if size < 5_000:
                fail(f"PDF is suspiciously small ({size} bytes)")
        else:
            fail(f"PDF not found at {pdf_path}")
    else:
        print("  skipped — analysis did not complete")

    # ---------------------------------------------------------------- #
    print(f"\n{'=' * 74}")
    if FAILURES:
        print(f"  DEMO FAILED — {len(FAILURES)} problem(s):")
        for f in FAILURES:
            print(f"    · {f}")
        print("=" * 74)
        return 1

    print("  DEMO COMPLETE")
    print(f"    dashboard : http://{settings.api_host}:{settings.web_port}")
    print(f"    PDF       : {settings.out_dir / run['pdf'] if run else '—'}")
    print("=" * 74)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
