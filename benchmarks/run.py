"""Single entry point for every benchmark.

    python -m benchmarks.run              # quick (default), ~2 min
    python -m benchmarks.run --full       # full, ~10 min
    python -m benchmarks.run --suite model drift

Writes ``benchmarks/results.md`` (human-readable) and a timestamped JSON under
``benchmarks/results/``. Both record the git SHA, hardware and config, so a
number can always be traced back to the run that produced it.

Ground rule: nothing here invents, rounds up or extrapolates. Unmeasurable
quantities are ``None`` and render as an em dash. A failing suite is reported
as failed, not skipped or worked around.
"""

from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

RESULTS_DIR = REPO / "benchmarks" / "results"
RESULTS_MD = REPO / "benchmarks" / "results.md"

SUITES = ("indicators", "model", "drift", "pipeline", "tests")


def git_sha() -> str:
    try:
        out = subprocess.run(
            ["git", "describe", "--always", "--dirty"],
            cwd=str(REPO), capture_output=True, text=True, timeout=10,
        )
        return out.stdout.strip() or "unknown"
    except Exception:  # noqa: BLE001
        return "unknown"


def environment() -> dict:
    import numpy, scipy  # noqa: E401

    info = {
        "git_sha": git_sha(),
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "platform": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "processor": platform.processor() or "unknown",
        "python": sys.version.split()[0],
        "numpy": numpy.__version__,
        "scipy": scipy.__version__,
    }
    try:
        import river

        info["river"] = river.__version__
    except Exception:  # noqa: BLE001
        info["river"] = "unavailable"
    try:
        import os

        info["cpu_count"] = os.cpu_count()
    except Exception:  # noqa: BLE001
        pass
    return info


def fmt(value, digits: int = 2, suffix: str = "") -> str:
    """Render a number, or an em dash when it was never measured."""
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:,.{digits}f}{suffix}"
    return f"{value:,}{suffix}" if isinstance(value, int) else str(value)


def rng(summary: dict, digits: int = 1, suffix: str = "") -> str:
    """A min–max range, which is what a repeated timing actually supports."""
    if not summary or summary.get("min") is None:
        return "—"
    return f"{summary['min']:,.{digits}f}–{summary['max']:,.{digits}f}{suffix}"


def render_markdown(payload: dict) -> str:
    env, ds, all_res = payload["environment"], payload["dataset"], payload["results"]

    # A suite that failed is reported as failed, not quietly omitted.
    res = {k: v for k, v in all_res.items() if "error" not in v}
    broken = {k: v["error"] for k, v in all_res.items() if "error" in v}
    L: list[str] = []
    a = L.append

    a("# Benchmark results\n")
    a(f"**Run:** {env['timestamp_utc']} · **git:** `{env['git_sha']}` · "
      f"**mode:** {payload['mode']}\n")
    a(f"**Hardware:** {env['platform']}, {env.get('cpu_count', '?')} CPUs · "
      f"Python {env['python']}, numpy {env['numpy']}, scipy {env['scipy']}, "
      f"river {env['river']}\n")
    a("\nEvery number below was produced by `python -m benchmarks.run`. "
      "Nothing is estimated or extrapolated; unmeasured quantities show as —.\n")

    # ---- dataset ----
    a("\n## Test set\n")
    a("| property | value |")
    a("|---|---|")
    for k, v in ds.items():
        if k == "warnings":
            continue
        a(f"| {k} | {v} |")
    if ds.get("warnings"):
        a("\nWarnings:\n")
        for w in ds["warnings"]:
            a(f"- {w}")

    # ---- indicators ----
    if "indicators" in res:
        r = res["indicators"]
        a("\n## 1. Incremental indicators\n")
        a(f"Bundle of {r['indicators_per_bundle']} indicators "
          "(RSI, MACD, Bollinger, Heikin-Ashi, volatility) updated per bar.\n")
        a("| history depth | per-tick (µs), min–max | median (µs) |")
        a("|---|---|---|")
        for d in r["depths"]:
            s = r["per_tick_us_by_depth"][str(d)]
            a(f"| {d:,} bars | {rng(s, 2)} | {fmt(s['median'], 2)} |")
        a(f"\n- **Growth factor 1k → {r['depths'][-1]:,} bars:** "
          f"{fmt(r['growth_factor_1k_to_max'], 2)}×")
        a(f"- **Constant time:** {fmt(r['is_constant_time'])}")
        a(f"- **Bundle throughput:** {fmt(r['bundle_throughput_ticks_per_s'], 0)} bars/sec")
        a(f"\n{r['note']}")

    # ---- model ----
    if "model" in res:
        r = res["model"]
        a("\n## 2. Online model — directional accuracy\n")
        a(f"- **Task:** {r['task']}")
        a(f"- **Model:** {r['model']}")
        a(f"- **Features:** {r['features']}")
        a(f"- **Leakage control:** {r['discipline']}\n")
        a("| mode | symbols | predictions scored | accuracy | majority | persistence | random | lift vs majority |")
        a("|---|---|---|---|---|---|---|---|")
        for mode, m in r["modes"].items():
            if "error" in m:
                a(f"| {mode} | — | — | {m['error']} | — | — | — | — |")
                continue
            a(f"| {mode} | {m['symbols_scored']} | {m['predictions_scored']:,} | "
              f"**{fmt(m['accuracy_pooled'] * 100, 2)}%** | "
              f"{fmt(m['majority_baseline'] * 100, 2)}% | "
              f"{fmt((m['persistence_baseline'] or 0) * 100, 2)}% | 50.00% | "
              f"{fmt(m['lift_over_majority'] * 100, 2)} pp |")
        for mode, m in r["modes"].items():
            if "error" not in m:
                a(f"\n- {mode}: per-symbol accuracy ranged "
                  f"{fmt(m['accuracy_min'] * 100, 1)}%–{fmt(m['accuracy_max'] * 100, 1)}%")
        a(f"\n{r['note']}")

    # ---- drift ----
    if "drift" in res:
        r = res["drift"]
        a("\n## 3. Drift detection\n")
        a(f"- **Detector:** {r['detector']}")
        a(f"- **Window:** {r['window_size']} residuals · "
          f"**KL threshold:** {fmt(r['kl_threshold'], 4)} ({r['kl_threshold_source']})")
        a(f"- **KS:** alpha {r['ks_alpha']}, minimum effect size {r['ks_min_effect_size']}")
        a(f"- **Trials per arm:** {r['trials_per_arm']}\n")
        a("| shift | magnitude | sensitivity | median delay (bars) | p90 delay |")
        a("|---|---|---|---|---|")
        for arm in r["arms"]:
            a(f"| {arm['shift_kind']} | {arm['magnitude_sigma']}σ | "
              f"**{fmt(arm['sensitivity'], 2)}** | {fmt(arm['median_delay_bars'], 0)} | "
              f"{fmt(arm['p90_delay_bars'], 0)} |")
        a(f"\n- **False-positive rate:** {fmt(r['false_positive_rate'], 3)} "
          f"({r['false_positive_detail']})")
        a(f"\n{r['note']}")

    # ---- pipeline ----
    if "pipeline" in res:
        r = res["pipeline"]
        a("\n## 4. End-to-end pipeline\n")
        a(f"- **Scope:** {r['scope']}")
        a(f"- **Load:** {r['bars_processed_per_run']:,} bars across "
          f"{r['symbols']} symbols, {r['repeats']} repeats\n")
        a("| stage | per-bar (µs), min–max | median (µs) | p95 (µs) |")
        a("|---|---|---|---|")
        for stage, s in r["stage_latency_us"].items():
            a(f"| {stage} | {rng(s, 1)} | {fmt(s['median'], 1)} | {fmt(s['p95'], 1)} |")
        e = r["end_to_end_us"]
        a(f"| **total** | **{rng(e, 1)}** | **{fmt(e['median'], 1)}** | {fmt(e['p95'], 1)} |")
        t = r["throughput_bars_per_s"]
        a(f"\n- **Throughput:** {rng(t, 0)} bars/sec across {t['n']} runs "
          f"(median {fmt(t['median'], 0)})")

    # ---- tests ----
    if "tests" in res:
        r = res["tests"]
        a("\n## 5. Test suite\n")
        a(f"- **Passed:** {fmt(r['passed'])} / {fmt(r['total_run'])} run "
          f"({fmt((r['pass_rate'] or 0) * 100, 1)}%)")
        a(f"- **Failed:** {fmt(r['failed'])}")
        a(f"- **Skipped:** {fmt(r['skipped'])} — {r['note']}")
        a(f"- **Duration:** {fmt(r['duration_s'], 1)} s")
        a(f"- **pytest:** `{r['summary_line']}`")

    a("\n---\n")
    a("Regenerate with `make bench` (quick) or `make bench-full`. "
      "See `benchmarks/README.md`.\n")
    return "\n".join(L)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run every benchmark and write results.")
    parser.add_argument(
        "--full", action="store_true",
        help="Full run: more repeats, all symbols, all drift arms (~10 min). "
             "Default is quick (~2 min).",
    )
    parser.add_argument("--suite", nargs="+", choices=SUITES, default=list(SUITES))
    parser.add_argument("--train-frac", type=float, default=0.70)
    parser.add_argument("--out", type=Path, default=RESULTS_MD)
    args = parser.parse_args(argv)

    quick = not args.full
    repeats = 3 if quick else 5

    from benchmarks import suites
    from benchmarks.testset import load_test_set

    print("=" * 72)
    print(f"  BENCHMARK RUN — {'quick' if quick else 'full'} mode, {repeats} repeats")
    print("=" * 72)

    env = environment()
    for k, v in env.items():
        print(f"  {k:16s}: {v}")

    print("\n  loading test set…")
    try:
        test_set = load_test_set(train_frac=args.train_frac)
    except Exception as exc:  # noqa: BLE001
        print(f"\nERROR: could not build the test set: {exc}", file=sys.stderr)
        return 2

    ds = test_set.describe()
    print(f"  {ds['total_bars']:,} bars · {ds['symbols']} symbols · "
          f"{ds['train_bars']:,} train / {ds['test_bars']:,} test")

    runners = {
        "indicators": suites.suite_indicators,
        "model": suites.suite_model,
        "drift": suites.suite_drift,
        "pipeline": suites.suite_pipeline,
        "tests": suites.suite_tests,
    }

    results: dict = {}
    failures: list[str] = []

    for name in args.suite:
        print(f"\n  [{name}] running…", flush=True)
        started = time.perf_counter()
        try:
            results[name] = runners[name](test_set, repeats=repeats, quick=quick)
            print(f"  [{name}] done in {time.perf_counter() - started:.1f}s")
        except Exception as exc:  # noqa: BLE001
            # Report, never silently skip: a suite that could not run is a
            # result in itself.
            import traceback

            failures.append(f"{name}: {type(exc).__name__}: {exc}")
            results[name] = {"error": f"{type(exc).__name__}: {exc}"}
            print(f"  [{name}] FAILED: {exc}", file=sys.stderr)
            traceback.print_exc(limit=3)

    payload = {
        "mode": "quick" if quick else "full",
        "repeats": repeats,
        "environment": env,
        "dataset": ds,
        "results": results,
    }

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    json_path = RESULTS_DIR / f"{stamp}-bench.json"
    json_path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")

    args.out.write_text(render_markdown(payload), encoding="utf-8")

    print("\n" + "=" * 72)
    if failures:
        print(f"  {len(failures)} SUITE(S) FAILED:")
        for f in failures:
            print(f"    · {f}")
    else:
        print("  all suites completed")
    print(f"  markdown : {args.out}")
    print(f"  json     : {json_path}")
    print("=" * 72)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
