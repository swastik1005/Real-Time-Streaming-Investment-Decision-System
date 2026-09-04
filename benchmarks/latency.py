"""Measure per-stage latency, and prove the indicators are genuinely O(1).

Report claim C-09 says indicators update "in constant time"; claim C-01 says
the architecture avoids batch recomputation. Neither is established by the
parity tests, which only show the *values* are right. A rescan-based
implementation would pass parity perfectly while being O(n) per tick.

This harness measures per-tick update cost at increasing history depths. If
the operator is incremental, cost is flat as history grows from 1k to 100k
ticks. A rising line means it regressed to a rescan, and the check fails.

Every number here is measured, never asserted. Results are written to
``benchmarks/results/<timestamp>.json`` with the git SHA, platform, and Python
version, so a figure quoted in the report can be traced to the run that
produced it.

Usage::

    python -m benchmarks.latency --stage indicators
    python -m benchmarks.latency --stage indicators --depths 1000,10000,100000
"""

from __future__ import annotations

import argparse
import json
import platform
import statistics
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from services.pipeline.indicators.bollinger import BollingerBands
from services.pipeline.indicators.heikin_ashi import HeikinAshi
from services.pipeline.indicators.macd import MACD
from services.pipeline.indicators.rsi import RSI
from services.pipeline.indicators.vol import Volatility

RESULTS_DIR = Path(__file__).resolve().parent / "results"
DEFAULT_DEPTHS = (1_000, 10_000, 50_000, 100_000)

# Cost may not be perfectly flat: allocator behaviour, cache pressure, and OS
# scheduling all add noise at these timescales. A genuine O(n) regression grows
# by orders of magnitude over a 100x depth increase, so a 3x ceiling separates
# the two cases without being brittle. Documented rather than tuned to pass.
FLATNESS_CEILING = 3.0


@dataclass(slots=True)
class DepthMeasurement:
    """Per-tick timings measured at one history depth."""

    depth: int
    samples: int
    p50_us: float
    p95_us: float
    p99_us: float
    mean_us: float

    @classmethod
    def from_timings(cls, depth: int, timings_s: list[float]) -> "DepthMeasurement":
        us = sorted(t * 1e6 for t in timings_s)
        n = len(us)
        return cls(
            depth=depth,
            samples=n,
            p50_us=us[int(n * 0.50)],
            p95_us=us[int(n * 0.95)],
            p99_us=us[int(n * 0.99)],
            mean_us=statistics.fmean(us),
        )


@dataclass(slots=True)
class IndicatorResult:
    """Flatness verdict for one indicator across all depths."""

    name: str
    measurements: list[DepthMeasurement]
    growth_ratio: float
    is_constant_time: bool

    def render(self) -> str:
        head = f"  {self.name:<14}"
        cells = "".join(f"{m.p50_us:>10.3f}" for m in self.measurements)
        verdict = "OK" if self.is_constant_time else "NOT O(1)"
        return f"{head}{cells}{self.growth_ratio:>10.2f}x  {verdict}"


@dataclass(slots=True)
class BenchmarkRun:
    """One complete benchmark invocation, serialised to JSON."""

    stage: str
    timestamp: str
    git_sha: str
    platform: str
    python_version: str
    depths: list[int]
    flatness_ceiling: float
    results: list[IndicatorResult] = field(default_factory=list)

    @property
    def all_constant_time(self) -> bool:
        return all(r.is_constant_time for r in self.results)


def _git_sha() -> str:
    """Current commit, or a marker when unavailable.

    Never fabricates a SHA: an unidentifiable run is worse than an obviously
    unidentified one, because a report figure could be traced to the wrong code.
    """
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if out.returncode == 0:
            sha = out.stdout.strip()
            dirty = subprocess.run(
                ["git", "status", "--porcelain"], capture_output=True, text=True, timeout=5
            )
            return f"{sha}-dirty" if dirty.stdout.strip() else sha
    except Exception:  # noqa: BLE001
        pass
    return "unknown"


def _make_bars(n: int, seed: int = 20260828) -> dict[str, np.ndarray]:
    """A deterministic OHLC series long enough for the deepest measurement."""
    rng = np.random.default_rng(seed)
    close = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.006, n)))
    intrabar = np.abs(rng.normal(0.0, 0.003, n)) * close
    open_ = np.concatenate([[100.0], close[:-1]])
    high = np.maximum(open_, close) + intrabar
    low = np.maximum(np.minimum(open_, close) - intrabar, 0.01)
    return {"open": open_, "high": high, "low": low, "close": close}


def _measure(factory, bars: dict[str, np.ndarray], depth: int, probe: int) -> DepthMeasurement:
    """Warm an indicator to ``depth`` bars, then time the next ``probe`` updates.

    Timing only after the warm-up is the point: it isolates the marginal cost
    of one update against an operator that already holds ``depth`` bars of
    history. An implementation that rescans will show that cost growing with
    depth; a truly incremental one will not.
    """
    ind = factory()
    o, h, l, c = bars["open"], bars["high"], bars["low"], bars["close"]

    for i in range(depth):
        ind.update(open=o[i], high=h[i], low=l[i], close=c[i])

    timings: list[float] = []
    clock = time.perf_counter
    for i in range(depth, depth + probe):
        start = clock()
        ind.update(open=o[i], high=h[i], low=l[i], close=c[i])
        timings.append(clock() - start)

    return DepthMeasurement.from_timings(depth, timings)


def run_indicator_stage(depths: tuple[int, ...], probe: int) -> list[IndicatorResult]:
    """Measure every indicator at every depth."""
    factories = {
        "RSI": lambda: RSI(14),
        "MACD": MACD,
        "Bollinger": lambda: BollingerBands(20, 2.0),
        "HeikinAshi": HeikinAshi,
        "Volatility": lambda: Volatility(20),
    }

    bars = _make_bars(max(depths) + probe + 10)
    results: list[IndicatorResult] = []

    for name, factory in factories.items():
        measurements = [_measure(factory, bars, d, probe) for d in depths]
        # Compare the deepest against the shallowest. Under O(1) this is ~1.0;
        # under O(n) with a 100x depth increase it would be enormous.
        first, last = measurements[0].p50_us, measurements[-1].p50_us
        ratio = last / first if first > 0 else float("inf")
        results.append(
            IndicatorResult(
                name=name,
                measurements=measurements,
                growth_ratio=ratio,
                is_constant_time=ratio <= FLATNESS_CEILING,
            )
        )
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--stage",
        default="indicators",
        choices=["indicators"],
        help="Pipeline stage to measure. Later stages land with their phases.",
    )
    parser.add_argument(
        "--depths",
        default=",".join(str(d) for d in DEFAULT_DEPTHS),
        help="Comma-separated history depths to probe.",
    )
    parser.add_argument(
        "--probe", type=int, default=2_000, help="Updates timed at each depth."
    )
    parser.add_argument("--out", type=Path, default=RESULTS_DIR)
    args = parser.parse_args(argv)

    depths = tuple(int(d) for d in args.depths.split(",") if d.strip())
    if not depths:
        parser.error("--depths produced an empty list")
    if args.probe < 100:
        parser.error("--probe must be >= 100 for percentiles to mean anything")

    print(f"stage={args.stage}  depths={list(depths)}  probe={args.probe} updates\n")
    print("  per-tick p50 (microseconds) by history depth")
    header = "".join(f"{d:>10,}" for d in depths)
    print(f"  {'indicator':<14}{header}{'growth':>10}   verdict")
    print("  " + "-" * (14 + 10 * len(depths) + 20))

    results = run_indicator_stage(depths, args.probe)
    for r in results:
        print(r.render())

    run = BenchmarkRun(
        stage=args.stage,
        timestamp=datetime.now(timezone.utc).isoformat(),
        git_sha=_git_sha(),
        platform=f"{platform.system()} {platform.release()} ({platform.machine()})",
        python_version=sys.version.split()[0],
        depths=list(depths),
        flatness_ceiling=FLATNESS_CEILING,
        results=results,
    )

    args.out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = args.out / f"{stamp}-{args.stage}.json"
    path.write_text(json.dumps(asdict(run), indent=2), encoding="utf-8")

    print(f"\n  git={run.git_sha}  {run.platform}  py{run.python_version}")
    print(f"  written: {path}")

    if not run.all_constant_time:
        failed = [r.name for r in results if not r.is_constant_time]
        print(
            f"\nFAIL: {failed} grew more than {FLATNESS_CEILING}x across a "
            f"{depths[-1] // depths[0]}x depth increase. These are not O(1) "
            f"per tick, so claim C-09 does not hold for them.",
            file=sys.stderr,
        )
        return 1

    print(f"\n  PASS: all indicators flat within {FLATNESS_CEILING}x — C-09 holds.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
