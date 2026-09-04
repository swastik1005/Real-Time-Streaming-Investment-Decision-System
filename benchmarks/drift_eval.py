"""Evaluate the drift detector against labelled synthetic regime shifts.

Report §6.2 states "drift sensitivity: 0.85" and "false positives: 0.12"
without defining either quantity. Two numbers with no stated denominator, no
shift magnitude, and no detection horizon are not results. This script defines
them precisely and measures them.

**Definitions used here** (these belong in the report):

* **Sensitivity (recall)** — over trials that *contain* an injected shift, the
  fraction where the detector raised at least one alert within
  ``detection_horizon`` ticks after the shift point. Alerts raised *before* the
  shift do not count as detections; they are false positives.
* **False-positive rate** — over trials with *no* shift at all (stationary
  throughout), the fraction where the detector raised any alert. Measured per
  *trial*, not per tick: one spurious episode is one false positive, which is
  what an operator experiences.
* **Detection delay** — ticks between the shift point and the first qualifying
  alert, over detected trials only. Undetected trials are excluded from the
  delay statistic and counted in the recall denominator instead; averaging them
  in as some large number would conflate two different failures.

Sensitivity is meaningless without a stated shift magnitude — any detector
reaches 1.0 on a large enough shift and 0.0 on a small enough one — so results
are reported as a curve over magnitudes rather than a single number.

Usage::

    python -m benchmarks.drift_eval
    python -m benchmarks.drift_eval --trials 100 --window 300
    python -m benchmarks.drift_eval --calibrate
"""

from __future__ import annotations

import argparse
import json
import platform
import statistics
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from benchmarks.latency import RESULTS_DIR, _git_sha
from services.ml.drift.kl import kl_divergence
from services.ml.drift.sliding_window_detector import (
    DetectorConfig,
    SlidingWindowDetector,
)

BASE_TS = datetime(2026, 8, 28, 13, 30, tzinfo=timezone.utc)


@dataclass(slots=True)
class ArmResult:
    """Detector performance at one shift magnitude for one shift kind."""

    shift_kind: str
    magnitude: float
    trials: int
    detected: int
    sensitivity: float
    mean_delay_ticks: float | None
    median_delay_ticks: float | None
    p90_delay_ticks: float | None
    early_alerts: int


@dataclass(slots=True)
class EvalRun:
    timestamp: str
    git_sha: str
    platform: str
    python_version: str
    window_size: int
    kl_bins: int
    kl_threshold: float
    kl_false_positive_rate_target: float
    ks_alpha: float
    ks_min_effect_size: float
    cooldown_ticks: int
    detection_horizon: int
    trials_per_arm: int
    false_positive_rate: float
    false_positive_trials: int
    arms: list[ArmResult] = field(default_factory=list)


def _config(window: int, cooldown: int) -> DetectorConfig:
    return DetectorConfig(window_size=window, cooldown_ticks=cooldown)


def _run_trial(
    series: list[float], config: DetectorConfig
) -> list[int]:
    """Return the tick indices at which alerts fired."""
    detector = SlidingWindowDetector("EVAL", config)
    fired: list[int] = []
    for i, value in enumerate(series):
        outcome = detector.update(value, event_ts=BASE_TS + timedelta(seconds=i * 60))
        if outcome.fired:
            fired.append(i)
    return fired


def _make_series(
    rng: np.random.Generator,
    *,
    pre_n: int,
    post_n: int,
    kind: str,
    magnitude: float,
) -> list[float]:
    """Residual series with an optional regime shift at ``pre_n``.

    ``kind="none"`` produces a stationary control. Magnitudes are in units of
    the pre-shift standard deviation, so they are comparable across kinds.
    """
    pre = rng.normal(0.0, 1.0, pre_n)
    if kind == "mean":
        post = rng.normal(magnitude, 1.0, post_n)
    elif kind == "variance":
        post = rng.normal(0.0, magnitude, post_n)
    elif kind == "none":
        post = rng.normal(0.0, 1.0, post_n)
    else:
        raise ValueError(f"unknown shift kind: {kind}")
    return list(pre) + list(post)


def evaluate_arm(
    *,
    kind: str,
    magnitude: float,
    trials: int,
    config: DetectorConfig,
    pre_n: int,
    post_n: int,
    horizon: int,
    seed: int,
) -> ArmResult:
    rng = np.random.default_rng(seed)
    detected = 0
    early = 0
    delays: list[int] = []

    for _ in range(trials):
        series = _make_series(
            rng, pre_n=pre_n, post_n=post_n, kind=kind, magnitude=magnitude
        )
        fired = _run_trial(series, config)

        # Alerts before the shift are false positives, not detections.
        early += sum(1 for i in fired if i < pre_n)
        qualifying = [i for i in fired if pre_n <= i <= pre_n + horizon]
        if qualifying:
            detected += 1
            delays.append(qualifying[0] - pre_n)

    return ArmResult(
        shift_kind=kind,
        magnitude=magnitude,
        trials=trials,
        detected=detected,
        sensitivity=detected / trials if trials else 0.0,
        mean_delay_ticks=statistics.fmean(delays) if delays else None,
        median_delay_ticks=statistics.median(delays) if delays else None,
        p90_delay_ticks=(
            float(np.percentile(delays, 90)) if len(delays) >= 2 else None
        ),
        early_alerts=early,
    )


def evaluate_false_positives(
    *, trials: int, config: DetectorConfig, pre_n: int, post_n: int, seed: int
) -> tuple[float, int]:
    """Fraction of stationary trials that produced any alert."""
    rng = np.random.default_rng(seed)
    spurious = 0
    for _ in range(trials):
        series = _make_series(
            rng, pre_n=pre_n, post_n=post_n, kind="none", magnitude=0.0
        )
        if _run_trial(series, config):
            spurious += 1
    return (spurious / trials if trials else 0.0), spurious


def calibrate(window: int, bins_options: tuple[int, ...], trials: int) -> None:
    """Print the measured null distribution of KL. Regenerates the kl.py table."""
    rng = np.random.default_rng(99)
    print(f"Null distribution of KL between two independent N(0,1) draws")
    print(f"({trials} trials per row)\n")
    print(f"  {'window':>7}{'bins':>6}{'mean':>10}{'p50':>10}{'p95':>10}{'p99':>10}")
    print("  " + "-" * 53)
    for w in (100, window, 500):
        for b in bins_options:
            vals = [
                kl_divergence(
                    rng.normal(0, 1, w), rng.normal(0, 1, w), bins=b
                ).divergence
                for _ in range(trials)
            ]
            v = np.array(vals)
            print(
                f"  {w:>7}{b:>6}{v.mean():>10.4f}{np.percentile(v, 50):>10.4f}"
                f"{np.percentile(v, 95):>10.4f}{np.percentile(v, 99):>10.4f}"
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--trials", type=int, default=40, help="Trials per arm.")
    parser.add_argument("--window", type=int, default=150, help="Detector window size.")
    parser.add_argument("--cooldown", type=int, default=0)
    parser.add_argument(
        "--horizon", type=int, default=400, help="Ticks after the shift that count."
    )
    parser.add_argument("--seed", type=int, default=20260828)
    parser.add_argument("--out", type=Path, default=RESULTS_DIR)
    parser.add_argument(
        "--calibrate",
        action="store_true",
        help="Print the measured KL null distribution and exit.",
    )
    args = parser.parse_args(argv)

    if args.calibrate:
        calibrate(args.window, (10, 15, 20, 30), 400)
        return 0

    config = _config(args.window, args.cooldown)
    pre_n = args.window * 3
    post_n = args.window * 3

    print(
        f"window={args.window}  bins={config.kl_bins}  "
        f"kl_threshold={config.effective_kl_threshold:.4f} "
        f"(calibrated for FPR={config.kl_false_positive_rate:.0%})"
    )
    print(
        f"ks_alpha={config.ks_alpha}  ks_min_effect={config.ks_min_effect_size}  "
        f"horizon={args.horizon} ticks  trials={args.trials}/arm\n"
    )

    arms: list[ArmResult] = []
    seed = args.seed
    specs = [
        ("mean", m) for m in (0.25, 0.5, 1.0, 2.0)
    ] + [("variance", m) for m in (1.5, 2.0, 3.0)]

    print(f"  {'shift':<10}{'magnitude':>10}{'sensitivity':>13}"
          f"{'median delay':>14}{'p90 delay':>11}")
    print("  " + "-" * 58)

    for kind, magnitude in specs:
        seed += 1
        arm = evaluate_arm(
            kind=kind,
            magnitude=magnitude,
            trials=args.trials,
            config=config,
            pre_n=pre_n,
            post_n=post_n,
            horizon=args.horizon,
            seed=seed,
        )
        arms.append(arm)
        med = f"{arm.median_delay_ticks:.0f}" if arm.median_delay_ticks is not None else "—"
        p90 = f"{arm.p90_delay_ticks:.0f}" if arm.p90_delay_ticks is not None else "—"
        print(
            f"  {kind:<10}{magnitude:>10.2f}{arm.sensitivity:>13.2f}"
            f"{med:>14}{p90:>11}"
        )

    fpr, spurious = evaluate_false_positives(
        trials=args.trials, config=config, pre_n=pre_n, post_n=post_n, seed=seed + 1
    )
    print(
        f"\n  false-positive rate: {fpr:.3f}  "
        f"({spurious}/{args.trials} stationary trials raised any alert)"
    )

    run = EvalRun(
        timestamp=datetime.now(timezone.utc).isoformat(),
        git_sha=_git_sha(),
        platform=f"{platform.system()} {platform.release()} ({platform.machine()})",
        python_version=sys.version.split()[0],
        window_size=args.window,
        kl_bins=config.kl_bins,
        kl_threshold=config.effective_kl_threshold,
        kl_false_positive_rate_target=config.kl_false_positive_rate,
        ks_alpha=config.ks_alpha,
        ks_min_effect_size=config.ks_min_effect_size,
        cooldown_ticks=args.cooldown,
        detection_horizon=args.horizon,
        trials_per_arm=args.trials,
        false_positive_rate=fpr,
        false_positive_trials=args.trials,
        arms=arms,
    )

    args.out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = args.out / f"{stamp}-drift-eval.json"
    path.write_text(json.dumps(asdict(run), indent=2), encoding="utf-8")

    print(f"\n  git={run.git_sha}  {run.platform}  py{run.python_version}")
    print(f"  written: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
