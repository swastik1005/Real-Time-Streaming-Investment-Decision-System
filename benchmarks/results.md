# Benchmark results

**Run:** 2026-09-03T18:32:03.121322+00:00 · **git:** `baf4d22-dirty` · **mode:** full

**Hardware:** Windows 11 (AMD64), 12 CPUs · Python 3.12.2, numpy 2.5.2, scipy 1.18.1, river 0.26.1


Every number below was produced by `python -m benchmarks.run`. Nothing is estimated or extrapolated; unmeasured quantities show as —.


## Test set

| property | value |
|---|---|
| source | data\replay |
| provenance | Yahoo Finance 5-minute OHLCV, committed to the repo |
| symbols | 60 |
| total_bars | 22560 |
| bars_per_symbol | 376 |
| span_utc | 2026-08-24T13:30:00+00:00 .. 2026-08-28T18:45:00+00:00 |
| split | temporal (chronological), per symbol |
| train_frac | 0.7 |
| train_bars | 15780 |
| test_bars | 6780 |
| rejected_rows | 0 |

## 1. Incremental indicators

Bundle of 5 indicators (RSI, MACD, Bollinger, Heikin-Ashi, volatility) updated per bar.

| history depth | per-tick (µs), min–max | median (µs) |
|---|---|---|
| 1,000 bars | 15.60–18.69 | 15.87 |
| 10,000 bars | 16.77–17.25 | 16.84 |
| 50,000 bars | 16.49–20.63 | 16.61 |
| 100,000 bars | 16.15–19.31 | 17.02 |

- **Growth factor 1k → 100,000 bars:** 1.07×
- **Constant time:** yes
- **Bundle throughput:** 58,752 bars/sec

growth_factor is median per-tick cost at the deepest history divided by that at 1k. Below 2.0 is treated as flat; a genuine O(n) implementation would grow ~50-100x across this range.

## 2. Online model — directional accuracy

- **Task:** next-bar direction (sign of 1-step-ahead log return)
- **Model:** river HoeffdingAdaptiveTreeRegressor, one instance per symbol
- **Features:** RSI, MACD, MACD histogram, Bollinger %B, Heikin-Ashi close, realised vol, ATR
- **Leakage control:** learn-after-predict; a label is only learned once its bar has passed

| mode | symbols | predictions scored | accuracy | majority | persistence | random | lift vs majority |
|---|---|---|---|---|---|---|---|
| holdout | 60 | 6,645 | **50.40%** | 53.41% | 47.61% | 50.00% | -3.01 pp |
| prequential | 60 | 19,854 | **49.69%** | 51.82% | 48.26% | 50.00% | -2.13 pp |

- holdout: per-symbol accuracy ranged 41.1%–64.0%

- prequential: per-symbol accuracy ranged 42.9%–55.5%

Directional accuracy on 5-minute equity returns is near-random in the literature. The baselines are the point of this suite: a number near 0.50 with no lift is the expected, honest result.

## 3. Drift detection

- **Detector:** sliding-window KL divergence + two-sample KS test on HAT residuals
- **Window:** 150 residuals · **KL threshold:** 0.3306 (calibrated from window size and bin count for a 1% per-test FPR)
- **KS:** alpha 0.0001, minimum effect size 0.15
- **Trials per arm:** 40

| shift | magnitude | sensitivity | median delay (bars) | p90 delay |
|---|---|---|---|---|
| mean | 0.25σ | **0.15** | 148 | 238 |
| mean | 0.5σ | **0.70** | 120 | 156 |
| mean | 1.0σ | **1.00** | 75 | 103 |
| mean | 2.0σ | **1.00** | 47 | 56 |
| variance | 1.5σ | **0.40** | 141 | 173 |
| variance | 2.0σ | **0.93** | 118 | 144 |
| variance | 3.0σ | **1.00** | 76 | 93 |

- **False-positive rate:** 0.050 (2/40 stationary series raised any alert)

Sensitivity is the fraction of trials containing an injected shift where an alert fired within 400 bars of the shift point. FPR is per trial over fully stationary series.

## 4. End-to-end pipeline

- **Scope:** in-process: indicators -> HAT predict/learn -> drift detector. Excludes bus I/O.
- **Load:** 11,280 bars across 30 symbols, 5 repeats

| stage | per-bar (µs), min–max | median (µs) | p95 (µs) |
|---|---|---|---|
| indicators | 9.5–1,213.8 | 21.6 | 37.2 |
| hat | 1.8–53,847.6 | 55.3 | 112.6 |
| drift | 0.0–62,198.2 | 2.1 | 752.6 |
| **total** | **11.5–62,293.8** | **78.7** | 903.6 |

- **Throughput:** 2,206–2,248 bars/sec across 5 runs (median 2,210)

## 5. Test suite

- **Passed:** 335 / 335 run (100.0%)
- **Failed:** 0
- **Skipped:** 15 — skipped tests are the Kafka adapter contract, which needs a live broker
- **Duration:** 23.9 s
- **pytest:** `335 passed, 15 skipped, 1 warning in 22.66s`

---

Regenerate with `make bench` (quick) or `make bench-full`. See `benchmarks/README.md`.
