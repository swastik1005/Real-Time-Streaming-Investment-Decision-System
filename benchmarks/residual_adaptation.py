"""Demonstrate that residual variance rises at a regime shift, then recovers.

Phase 4 acceptance for claims C-12 and C-13. The report asserts the HAT
"updates incrementally with every market tick" and that residuals "provide a
real-time basis for anomaly and drift detection". Both are only meaningful if
the residual stream actually *reacts* to a regime change and the model actually
*adapts* to it. This script establishes both from a real run.

Method: a synthetic series whose return-generating rule changes at a known
tick. Before the shift, returns depend on a cyclic feature one way; after, the
relationship inverts and volatility rises. A model that adapts will show
residual variance spike at the shift and then decay as the tree restructures. A
model that does not adapt will show variance stay elevated.

The shift point is known here, which is exactly what makes this a usable
labelled fixture for the Phase 5 drift detector: detection delay and
false-positive rate need ground truth.

Outputs ``benchmarks/results/<timestamp>-residual-adaptation.json`` and a PNG.

Usage::

    python -m benchmarks.residual_adaptation
    python -m benchmarks.residual_adaptation --ticks 6000 --shift-at 3000
"""

from __future__ import annotations

import argparse
import json
import math
import platform
import statistics
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from benchmarks.latency import RESULTS_DIR, _git_sha
from services.ml.hat import HATPredictor

BASE_TS = datetime(2026, 8, 28, 13, 30, tzinfo=timezone.utc)


PRE_SHIFT_NOISE = 0.0008
POST_SHIFT_NOISE = 0.0020


@dataclass(slots=True)
class WindowStats:
    """Residual behaviour over one slice of the run.

    ``excess_variance`` is the figure that actually measures adaptation:
    residual variance minus the irreducible noise floor of the regime the
    window sits in.

    Measuring raw variance instead is a trap this script originally fell into.
    The injected shift raises noise volatility 2.5x, so the noise *floor* rises
    6.25x with it, and residual variance can never return to its pre-shift
    level however well the model adapts. The first version of this benchmark
    reported "no adaptation" for a model that had in fact converged to within
    0.2% of the new floor. Excess variance is immune to that.
    """

    label: str
    start_tick: int
    end_tick: int
    n: int
    mean_abs_residual: float
    residual_variance: float
    noise_floor_variance: float
    excess_variance: float


@dataclass(slots=True)
class AdaptationRun:
    timestamp: str
    git_sha: str
    platform: str
    python_version: str
    ticks: int
    shift_at: int
    horizon: int
    min_samples: int
    n_residuals: int
    windows: list[WindowStats]
    variance_spike_ratio: float
    recovery_ratio: float
    adapted: bool
    plot_path: str | None


def make_regime_series(n: int, shift_at: int, seed: int = 20260828) -> list[float]:
    """Prices whose return-generating rule inverts at ``shift_at``.

    Two things change at once, which is deliberate: real regime changes alter
    both the conditional mean and the variance, and a detector that only
    catches one of those is not much use.
    """
    rng = np.random.default_rng(seed)
    price = 100.0
    closes: list[float] = []

    for i in range(n):
        phase = i % 4
        if i < shift_at:
            drift = 0.0015 if phase < 2 else -0.0015
            noise = rng.normal(0.0, PRE_SHIFT_NOISE)
        else:
            drift = -0.0015 if phase < 2 else 0.0015  # relationship inverts
            noise = rng.normal(0.0, POST_SHIFT_NOISE)  # and volatility rises
        price *= math.exp(drift + noise)
        closes.append(price)

    return closes


def _window(residuals: list, label: str, lo: int, hi: int, shift_at: int) -> WindowStats:
    sel = [r for r in residuals if lo <= r[0] < hi]
    vals = [r[1] for r in sel]
    sigma = PRE_SHIFT_NOISE if hi <= shift_at else POST_SHIFT_NOISE
    floor = sigma * sigma
    var = statistics.pvariance(vals) if len(vals) > 1 else 0.0
    return WindowStats(
        label=label,
        start_tick=lo,
        end_tick=hi,
        n=len(vals),
        mean_abs_residual=statistics.fmean(abs(v) for v in vals) if vals else 0.0,
        residual_variance=var,
        noise_floor_variance=floor,
        # Clamped at zero: sampling noise can put a window's measured variance
        # a hair under the theoretical floor.
        excess_variance=max(var - floor, 0.0),
    )


def _plot(residuals: list, shift_at: int, path: Path, windows: list[WindowStats]) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    ticks = [r[0] for r in residuals]
    vals = [r[1] for r in residuals]

    # Rolling variance makes the regime change legible; the raw residual
    # scatter alone mostly shows noise.
    win = 100
    roll_ticks, roll_var = [], []
    for i in range(win, len(vals)):
        roll_ticks.append(ticks[i])
        roll_var.append(statistics.pvariance(vals[i - win : i]))

    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(11, 7), sharex=True)

    ax1.plot(ticks, vals, linewidth=0.4, color="#5BC8C0")
    ax1.axvline(shift_at, color="#E2603F", linestyle="--", linewidth=1.5,
                label=f"regime shift (tick {shift_at:,})")
    ax1.axhline(0.0, color="#7C9498", linewidth=0.6)
    ax1.set_ylabel("residual (actual − predicted)")
    ax1.set_title("HAT residual stream across an injected regime shift")
    ax1.legend(loc="upper left", fontsize=9)

    ax2.plot(roll_ticks, roll_var, linewidth=1.2, color="#E8A33D")
    ax2.axvline(shift_at, color="#E2603F", linestyle="--", linewidth=1.5)
    ax2.set_ylabel(f"rolling variance ({win}-tick)")
    ax2.set_xlabel("tick")
    ax2.set_yscale("log")

    for w in windows:
        ax2.axvspan(w.start_tick, w.end_tick, alpha=0.07, color="#294249")

    fig.tight_layout()
    fig.savefig(path, dpi=130)
    plt.close(fig)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--ticks", type=int, default=6_000)
    parser.add_argument("--shift-at", type=int, default=3_000)
    parser.add_argument("--horizon", type=int, default=1)
    parser.add_argument("--min-samples", type=int, default=100)
    parser.add_argument("--out", type=Path, default=RESULTS_DIR)
    args = parser.parse_args(argv)

    if not 0 < args.shift_at < args.ticks:
        parser.error("--shift-at must be inside (0, --ticks)")

    closes = make_regime_series(args.ticks, args.shift_at)
    model = HATPredictor("SYNTH", horizon=args.horizon, min_samples=args.min_samples)

    residuals: list[tuple[int, float]] = []
    for i, close in enumerate(closes):
        _, r = model.observe(
            event_ts=BASE_TS + timedelta(seconds=i * 60),
            close=close,
            features={"phase": float(i % 4)},
        )
        if r is not None:
            # Index by the tick the prediction was made at, not the settlement
            # tick, so the timeline lines up with the injected shift.
            residuals.append((i - args.horizon, r.residual))

    shift = args.shift_at
    windows = [
        _window(residuals, "pre-shift (steady)", shift - 1_000, shift, shift),
        _window(residuals, "post-shift (impact)", shift, shift + 150, shift),
        _window(residuals, "post-shift (adapting)", shift + 150, shift + 1_000, shift),
        _window(residuals, "post-shift (recovered)", shift + 1_000, args.ticks, shift),
    ]

    pre, impact, recovered = windows[0], windows[1], windows[3]

    # Detection: raw variance must visibly jump, which is what a drift detector
    # downstream will key on.
    spike = (
        impact.residual_variance / pre.residual_variance
        if pre.residual_variance
        else float("inf")
    )
    # Adaptation: excess over the regime's own noise floor must collapse.
    # Raw variance cannot be used here -- see WindowStats.
    recovery = (
        impact.excess_variance / recovered.excess_variance
        if recovered.excess_variance > 0
        else float("inf")
    )

    # Adaptation means two things: the shift was visible in the residuals, and
    # the model then recovered its predictive edge. Either alone is not
    # adaptation.
    adapted = spike > 1.5 and recovery > 2.0

    args.out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    plot_path = args.out / f"{stamp}-residual-adaptation.png"
    _plot(residuals, shift, plot_path, windows)

    run = AdaptationRun(
        timestamp=datetime.now(timezone.utc).isoformat(),
        git_sha=_git_sha(),
        platform=f"{platform.system()} {platform.release()} ({platform.machine()})",
        python_version=sys.version.split()[0],
        ticks=args.ticks,
        shift_at=shift,
        horizon=args.horizon,
        min_samples=args.min_samples,
        n_residuals=len(residuals),
        windows=windows,
        variance_spike_ratio=spike,
        recovery_ratio=recovery,
        adapted=adapted,
        plot_path=plot_path.name,
    )

    json_path = args.out / f"{stamp}-residual-adaptation.json"
    json_path.write_text(json.dumps(asdict(run), indent=2), encoding="utf-8")

    print(f"ticks={args.ticks:,}  shift_at={shift:,}  residuals={len(residuals):,}\n")
    print(
        f"  {'window':<24}{'n':>7}{'mean|res|':>13}{'variance':>13}"
        f"{'noise floor':>13}{'excess':>13}"
    )
    print("  " + "-" * 84)
    for w in windows:
        print(
            f"  {w.label:<24}{w.n:>7,}{w.mean_abs_residual:>13.6f}"
            f"{w.residual_variance:>13.3e}{w.noise_floor_variance:>13.3e}"
            f"{w.excess_variance:>13.3e}"
        )

    print(
        f"\n  variance spike at shift  : {spike:>8.2f}x   "
        f"(raw variance, impact / pre-shift)"
    )
    print(
        f"  excess-variance recovery : {recovery:>8.2f}x   "
        f"(excess over noise floor, impact / recovered)"
    )
    print(
        "\n  Raw variance cannot return to its pre-shift level: the injected shift\n"
        "  raises the noise floor 6.25x, and no model can predict noise. Excess\n"
        "  over that floor is what measures adaptation."
    )
    print(f"\n  git={run.git_sha}  {run.platform}  py{run.python_version}")
    print(f"  written: {json_path}")
    print(f"           {plot_path}")

    if not adapted:
        print(
            f"\nFAIL: no adaptation observed (spike {spike:.2f}x, recovery "
            f"{recovery:.2f}x). The residual stream did not react to the "
            f"regime change, or the model did not recover its predictive edge.",
            file=sys.stderr,
        )
        return 1

    print("\n  PASS: residual variance rose at the shift, then recovered — C-12/C-13 hold.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
