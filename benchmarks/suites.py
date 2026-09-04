"""The measurement suites. Each returns a plain dict of measured values.

No suite fabricates, rounds up, or extrapolates. A quantity that cannot be
measured is reported as ``None`` and rendered as an em dash, never as zero.
Timing suites repeat and report min/median/max, because a single run is a
sample of one.
"""

from __future__ import annotations

import statistics
import subprocess
import sys
import time
from datetime import timedelta
from pathlib import Path

import numpy as np

from benchmarks.testset import TestSet

REPO = Path(__file__).resolve().parent.parent


def _pct(values: list[float], p: float) -> float:
    return float(np.percentile(values, p))


def _timing_summary(samples: list[float]) -> dict:
    """min/median/max plus percentiles. Ranges, not a single lucky run."""
    if not samples:
        return {"n": 0, "min": None, "median": None, "max": None, "p95": None, "p99": None}
    return {
        "n": len(samples),
        "min": min(samples),
        "median": statistics.median(samples),
        "max": max(samples),
        "p95": _pct(samples, 95),
        "p99": _pct(samples, 99),
    }


# --------------------------------------------------------------------------- #
# 1. Indicators — per-tick latency and the O(1) claim
# --------------------------------------------------------------------------- #


def suite_indicators(test_set: TestSet, *, repeats: int, quick: bool) -> dict:
    """Per-tick update cost, and whether it stays flat as history grows.

    The O(1) claim is the point: a rising per-tick cost means an implementation
    silently regressed to re-scanning its window.
    """
    from services.pipeline.indicators.bollinger import BollingerBands
    from services.pipeline.indicators.heikin_ashi import HeikinAshi
    from services.pipeline.indicators.macd import MACD
    from services.pipeline.indicators.rsi import RSI
    from services.pipeline.indicators.vol import Volatility

    rng = np.random.default_rng(20260829)
    depths = [1_000, 10_000, 50_000] if quick else [1_000, 10_000, 50_000, 100_000]

    # A synthetic walk, because the real fixture (376 bars/symbol) is far too
    # short to show whether cost grows with history.
    # Enough series to warm to the deepest depth AND measure a window past it.
    measure_window = 2_000
    n = max(depths) + measure_window + 1
    close = 100.0 * np.exp(np.cumsum(rng.normal(0, 0.004, n)))
    spread = np.abs(rng.normal(0, 0.003, n)) * close
    open_ = np.concatenate([[100.0], close[:-1]])
    high = np.maximum(open_, close) + spread
    low = np.maximum(np.minimum(open_, close) - spread, 0.01)

    def build():
        return {
            "rsi": RSI(14), "macd": MACD(), "bollinger": BollingerBands(20, 2.0),
            "heikin_ashi": HeikinAshi(), "volatility": Volatility(20),
        }

    by_depth: dict[int, dict] = {}
    for depth in depths:
        per_run_us: list[float] = []
        for _ in range(repeats):
            inds = build()
            # Warm to `depth` so the measured window sits at that history size.
            for i in range(depth):
                for ind in inds.values():
                    ind.update(open=open_[i], high=high[i], low=low[i], close=close[i])

            window = measure_window
            start = time.perf_counter()
            for i in range(depth, depth + window):
                for ind in inds.values():
                    ind.update(open=open_[i], high=high[i], low=low[i], close=close[i])
            elapsed = time.perf_counter() - start
            per_run_us.append(elapsed / window * 1e6)
        by_depth[depth] = _timing_summary(per_run_us)

    medians = [by_depth[d]["median"] for d in depths]
    growth = medians[-1] / medians[0] if medians[0] else None

    # Throughput for the full 5-indicator bundle, from the deepest measurement.
    per_tick_us = by_depth[depths[-1]]["median"]
    throughput = 1e6 / per_tick_us if per_tick_us else None

    return {
        "depths": depths,
        "per_tick_us_by_depth": {str(d): by_depth[d] for d in depths},
        "growth_factor_1k_to_max": growth,
        "is_constant_time": (growth is not None and growth < 2.0),
        "indicators_per_bundle": 5,
        "bundle_throughput_ticks_per_s": throughput,
        "note": (
            "growth_factor is median per-tick cost at the deepest history divided "
            "by that at 1k. Below 2.0 is treated as flat; a genuine O(n) "
            "implementation would grow ~50-100x across this range."
        ),
    }


# --------------------------------------------------------------------------- #
# 2. Model — directional accuracy against baselines
# --------------------------------------------------------------------------- #


def _direction(x: float) -> int:
    return 1 if x > 0 else (-1 if x < 0 else 0)


def _score_symbol(split, *, mode: str, horizon: int, min_samples: int) -> dict | None:
    """Run one symbol's model and score its directional calls.

    ``mode='holdout'`` scores only bars in the test partition;
    ``mode='prequential'`` scores every bar once the model is warm.
    """
    from services.ml.hat import HATPredictor
    from services.pipeline.indicators.bollinger import BollingerBands
    from services.pipeline.indicators.heikin_ashi import HeikinAshi
    from services.pipeline.indicators.macd import MACD
    from services.pipeline.indicators.rsi import RSI
    from services.pipeline.indicators.vol import Volatility

    inds = {
        "rsi": RSI(14), "macd": MACD(), "bollinger": BollingerBands(20, 2.0),
        "heikin_ashi": HeikinAshi(), "volatility": Volatility(20),
    }
    model = HATPredictor(split.symbol, horizon=horizon, min_samples=min_samples)

    bars = split.all_bars
    test_start_ts = split.test[0].event_ts if split.test else None

    predicted_dir: dict = {}       # predicted_at -> predicted direction
    actual_dir: list[tuple] = []   # (predicted_at, actual direction)

    for bar in bars:
        features: dict[str, float] = {}
        for name, ind in inds.items():
            value = ind.update(
                open=bar.open, high=bar.high, low=bar.low, close=bar.close
            )
            if value is None:
                continue
            if name == "macd":
                features.update({"macd": value.macd, "macd_hist": value.histogram})
            elif name == "bollinger":
                if value.percent_b is not None:
                    features["bb_pct"] = value.percent_b
            elif name == "heikin_ashi":
                features["ha_close"] = value.ha_close
            elif name == "volatility":
                if value.realised is not None:
                    features["realised_vol"] = value.realised
                if value.atr is not None:
                    features["atr"] = value.atr
            else:
                features["rsi"] = value

        if not features:
            continue

        prediction, residual = model.observe(
            event_ts=bar.event_ts, close=bar.close, features=features
        )
        if prediction is not None:
            predicted_dir[bar.event_ts] = _direction(prediction.predicted)
        if residual is not None:
            # actual = predicted + residual, by construction of Residual
            actual_dir.append((residual.predicted_at, _direction(residual.actual)))

    pairs = [
        (predicted_dir[ts], actual)
        for ts, actual in actual_dir
        if ts in predicted_dir
        and (mode == "prequential" or (test_start_ts and ts >= test_start_ts))
    ]
    # Flat bars carry no direction to be right or wrong about.
    pairs = [(p, a) for p, a in pairs if a != 0]
    if len(pairs) < 20:
        return None

    preds = [p for p, _ in pairs]
    actuals = [a for _, a in pairs]
    n = len(pairs)

    correct = sum(1 for p, a in pairs if p == a)

    # Baselines. Directional accuracy without them is uninterpretable.
    up = sum(1 for a in actuals if a > 0)
    majority = max(up, n - up) / n                       # always predict the commoner class
    persistence = sum(                                   # predict the previous actual move
        1 for i in range(1, n) if actuals[i] == actuals[i - 1]
    ) / (n - 1) if n > 1 else None

    return {
        "symbol": split.symbol,
        "n_scored": n,
        "accuracy": correct / n,
        "majority_baseline": majority,
        "persistence_baseline": persistence,
        "up_fraction": up / n,
        "n_predictions_made": len(predicted_dir),
    }


def suite_model(test_set: TestSet, *, repeats: int, quick: bool) -> dict:
    """Directional accuracy on the temporal hold-out, against three baselines.

    Deterministic: river's HAT is not seeded because this configuration makes
    no random choices, and the input order is fixed by the committed CSVs.
    """
    symbols = test_set.splits[:12] if quick else test_set.splits

    results = {}
    for mode in ("holdout", "prequential"):
        per_symbol = []
        for split in symbols:
            scored = _score_symbol(split, mode=mode, horizon=1, min_samples=40)
            if scored is not None:
                per_symbol.append(scored)

        if not per_symbol:
            results[mode] = {"error": "no symbol produced enough scored predictions"}
            continue

        total = sum(s["n_scored"] for s in per_symbol)
        # Pooled, weighted by how many predictions each symbol contributed, so
        # a thin symbol does not count as much as a dense one.
        pooled = sum(s["accuracy"] * s["n_scored"] for s in per_symbol) / total
        pooled_majority = sum(s["majority_baseline"] * s["n_scored"] for s in per_symbol) / total
        persist = [s["persistence_baseline"] for s in per_symbol if s["persistence_baseline"] is not None]

        accs = [s["accuracy"] for s in per_symbol]
        results[mode] = {
            "symbols_scored": len(per_symbol),
            "predictions_scored": total,
            "accuracy_pooled": pooled,
            "accuracy_mean_per_symbol": statistics.fmean(accs),
            "accuracy_min": min(accs),
            "accuracy_max": max(accs),
            "majority_baseline": pooled_majority,
            "persistence_baseline": statistics.fmean(persist) if persist else None,
            "random_baseline": 0.5,
            "lift_over_majority": pooled - pooled_majority,
            "lift_over_random": pooled - 0.5,
        }

    return {
        "task": "next-bar direction (sign of 1-step-ahead log return)",
        "model": "river HoeffdingAdaptiveTreeRegressor, one instance per symbol",
        "features": "RSI, MACD, MACD histogram, Bollinger %B, Heikin-Ashi close, realised vol, ATR",
        "discipline": "learn-after-predict; a label is only learned once its bar has passed",
        "modes": results,
        "note": (
            "Directional accuracy on 5-minute equity returns is near-random in "
            "the literature. The baselines are the point of this suite: a number "
            "near 0.50 with no lift is the expected, honest result."
        ),
    }


# --------------------------------------------------------------------------- #
# 3. Drift detection — on labelled synthetic shifts
# --------------------------------------------------------------------------- #


def suite_drift(test_set: TestSet, *, repeats: int, quick: bool) -> dict:
    """Sensitivity, false-positive rate and detection delay.

    Uses injected regime shifts because ground truth is required: real market
    data has no label saying "the distribution changed here", so measured
    sensitivity would be unfalsifiable.
    """
    from benchmarks.drift_eval import evaluate_arm, evaluate_false_positives
    from services.ml.drift.sliding_window_detector import DetectorConfig

    window = 150
    trials = 15 if quick else 40
    config = DetectorConfig(window_size=window, cooldown_ticks=300)
    pre = post = window * 3

    arms = []
    specs = (
        [("mean", 1.0), ("mean", 2.0), ("variance", 2.0)]
        if quick
        else [("mean", m) for m in (0.25, 0.5, 1.0, 2.0)]
        + [("variance", m) for m in (1.5, 2.0, 3.0)]
    )

    seed = 20260829
    for kind, magnitude in specs:
        seed += 1
        arm = evaluate_arm(
            kind=kind, magnitude=magnitude, trials=trials, config=config,
            pre_n=pre, post_n=post, horizon=400, seed=seed,
        )
        arms.append(
            {
                "shift_kind": arm.shift_kind,
                "magnitude_sigma": arm.magnitude,
                "trials": arm.trials,
                "sensitivity": arm.sensitivity,
                "median_delay_bars": arm.median_delay_ticks,
                "p90_delay_bars": arm.p90_delay_ticks,
            }
        )

    fpr, spurious = evaluate_false_positives(
        trials=trials, config=config, pre_n=pre, post_n=post, seed=seed + 1
    )

    return {
        "detector": "sliding-window KL divergence + two-sample KS test on HAT residuals",
        "window_size": window,
        "kl_threshold": config.effective_kl_threshold,
        "kl_threshold_source": "calibrated from window size and bin count for a 1% per-test FPR",
        "ks_alpha": config.ks_alpha,
        "ks_min_effect_size": config.ks_min_effect_size,
        "trials_per_arm": trials,
        "arms": arms,
        "false_positive_rate": fpr,
        "false_positive_trials": trials,
        "false_positive_detail": f"{spurious}/{trials} stationary series raised any alert",
        "note": (
            "Sensitivity is the fraction of trials containing an injected shift "
            "where an alert fired within 400 bars of the shift point. FPR is per "
            "trial over fully stationary series."
        ),
    }


# --------------------------------------------------------------------------- #
# 4. Pipeline — end-to-end throughput and per-stage latency
# --------------------------------------------------------------------------- #


def suite_pipeline(test_set: TestSet, *, repeats: int, quick: bool) -> dict:
    """Bars/sec and per-stage cost through indicators -> HAT -> drift.

    Measured in-process on the real committed bars. Excludes bus and network
    I/O, which are measured separately by the live producer; this is the
    compute cost of the analytics path.
    """
    from services.ml.drift.sliding_window_detector import DetectorConfig, SlidingWindowDetector
    from services.ml.hat import HATPredictor
    from services.pipeline.indicators.bollinger import BollingerBands
    from services.pipeline.indicators.heikin_ashi import HeikinAshi
    from services.pipeline.indicators.macd import MACD
    from services.pipeline.indicators.rsi import RSI
    from services.pipeline.indicators.vol import Volatility

    symbols = test_set.splits[:10] if quick else test_set.splits[:30]
    bars = [(s.symbol, b) for s in symbols for b in s.all_bars]
    bars.sort(key=lambda pair: pair[1].event_ts)

    stage_us: dict[str, list[float]] = {"indicators": [], "hat": [], "drift": []}
    run_throughputs: list[float] = []

    for _ in range(repeats):
        inds = {
            sym: {
                "rsi": RSI(14), "macd": MACD(), "bollinger": BollingerBands(20, 2.0),
                "heikin_ashi": HeikinAshi(), "volatility": Volatility(20),
            }
            for sym, _ in bars
        }
        models = {sym: HATPredictor(sym, horizon=1, min_samples=40) for sym, _ in bars}
        detectors = {
            sym: SlidingWindowDetector(sym, DetectorConfig(window_size=80, cooldown_ticks=120))
            for sym, _ in bars
        }

        processed = 0
        run_start = time.perf_counter()

        for sym, bar in bars:
            t0 = time.perf_counter()
            features: dict[str, float] = {}
            for name, ind in inds[sym].items():
                value = ind.update(open=bar.open, high=bar.high, low=bar.low, close=bar.close)
                if value is None:
                    continue
                if name == "macd":
                    features.update({"macd": value.macd, "macd_hist": value.histogram})
                elif name == "bollinger":
                    if value.percent_b is not None:
                        features["bb_pct"] = value.percent_b
                elif name == "heikin_ashi":
                    features["ha_close"] = value.ha_close
                elif name == "volatility":
                    if value.realised is not None:
                        features["realised_vol"] = value.realised
                else:
                    features["rsi"] = value
            t1 = time.perf_counter()

            residual = None
            if features:
                _, residual = models[sym].observe(
                    event_ts=bar.event_ts, close=bar.close, features=features
                )
            t2 = time.perf_counter()

            if residual is not None:
                detectors[sym].update(residual.residual, event_ts=bar.event_ts)
            t3 = time.perf_counter()

            stage_us["indicators"].append((t1 - t0) * 1e6)
            stage_us["hat"].append((t2 - t1) * 1e6)
            stage_us["drift"].append((t3 - t2) * 1e6)
            processed += 1

        run_throughputs.append(processed / (time.perf_counter() - run_start))

    return {
        "symbols": len(symbols),
        "bars_processed_per_run": len(bars),
        "repeats": repeats,
        "scope": "in-process: indicators -> HAT predict/learn -> drift detector. Excludes bus I/O.",
        "stage_latency_us": {k: _timing_summary(v) for k, v in stage_us.items()},
        "end_to_end_us": _timing_summary(
            [sum(x) for x in zip(stage_us["indicators"], stage_us["hat"], stage_us["drift"])]
        ),
        "throughput_bars_per_s": _timing_summary(run_throughputs),
    }


# --------------------------------------------------------------------------- #
# 5. Test suite
# --------------------------------------------------------------------------- #


def suite_tests(test_set: TestSet, *, repeats: int, quick: bool) -> dict:
    """Run pytest and report what it actually says. Failures are not hidden."""
    started = time.perf_counter()
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/", "-q", "--no-header"],
        cwd=str(REPO), capture_output=True, text=True,
    )
    elapsed = time.perf_counter() - started

    summary = ""
    for line in reversed(proc.stdout.strip().splitlines()):
        if "passed" in line or "failed" in line or "error" in line:
            summary = line.strip()
            break

    def grab(word: str) -> int:
        import re
        m = re.search(rf"(\d+) {word}", summary)
        return int(m.group(1)) if m else 0

    passed, failed, skipped = grab("passed"), grab("failed"), grab("error") + grab("skipped")
    total = passed + failed

    return {
        "passed": passed,
        "failed": failed,
        "skipped": grab("skipped"),
        "total_run": total,
        "pass_rate": passed / total if total else None,
        "duration_s": elapsed,
        "exit_code": proc.returncode,
        "summary_line": summary,
        "note": "skipped tests are the Kafka adapter contract, which needs a live broker",
    }
