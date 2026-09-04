# Measured Metrics

Every number here was produced by a script in `benchmarks/` from a real run and
written to `benchmarks/results/<timestamp>.json`. Nothing is transcribed by
hand or carried over from the report.

A metric that has not been measured is listed as **not measured** with the
reason. It is never filled in with the report's figure, and never with zero.

---

## Indicator update latency — claims C-09, C-10, C-01

**What this measures:** the marginal cost of one incremental indicator update,
in-process, against an operator already holding *N* bars of history. Warm-up is
excluded from timing so the figure is the true per-tick cost, not an average
that hides growth.

**Script:** `python -m benchmarks.latency --stage indicators --probe 3000`

| Indicator | p50 (µs) | p95 (µs) | p99 (µs) | growth 1k → 100k | O(1)? |
|---|---:|---:|---:|---:|---|
| RSI | 1.50 | 1.70 | 2.00 | 0.94× | yes |
| MACD | 2.30 | 3.80 | 5.20 | 1.00× | yes |
| Bollinger | 3.10 | 5.60 | 6.90 | 1.00× | yes |
| Heikin Ashi | 2.10 | 3.70 | 4.90 | 1.00× | yes |
| Volatility (5 estimators) | 4.90 | 7.10 | 9.80 | 1.02× | yes |
| **All five combined** | **13.90** | — | — | — | yes |

Run: git `a103c5a-dirty` · Windows 11 (AMD64) · Python 3.12.2 · 2026-08-28T16:54:50Z
Depths probed: 1,000 / 10,000 / 50,000 / 100,000 bars · 3,000 timed updates per depth
Raw: `benchmarks/results/20260828T165450Z-indicators.json`

### What the growth column establishes

Per-tick cost is flat across a **100× increase in history depth**. That is the
evidence for C-09's "constant time" and C-01's "no batch recompute" — a
rescanning implementation would grow roughly linearly and is caught by the same
check.

The check is verified to be capable of failing.
`tests/indicators/test_complexity.py` includes a deliberately O(n) rescanning
RSI as a negative control; it grows past the ceiling and is detected. A
flatness assertion that cannot fail would prove nothing, so the control is part
of the suite rather than a one-off sanity check.

### What this does *not* establish

**This is not a measurement of report §6.1's "Pathway updates 7–12 ms".** That
figure covers an end-to-end Pathway engine update — connector, table update,
and commit — of which indicator arithmetic is one small part. The number above
is the indicator computation alone, called directly in-process with no
streaming engine involved.

The two are not comparable, and the ~1,000× gap between them is a difference in
*what is being timed*, not evidence that the report's figure is wrong. C-46
remains **not measured**; it needs Pathway running, which the current
environment cannot do (see `docs/CLAIMS_AUDIT.md`, "Environment limitation").

---

## Indicator correctness — claim C-09

Not a latency metric, but the figure that makes the latency figure meaningful:
a fast indicator that is subtly wrong is worse than a slow correct one.

**Script:** `pytest tests/indicators/test_parity.py`

| Indicator | Reference | Max abs deviation | Tolerance | Notes |
|---|---|---:|---:|---|
| MACD (line) | `ta.trend.MACD` | 8.5e-14 | 1e-9 | Exact; identical `ewm(adjust=False)` seeding |
| MACD (signal) | `ta.trend.MACD` | 5.9e-14 after 150 bars | 1e-9 | Converges; see seeding note below |
| Bollinger | `ta.volatility.BollingerBands` | < 1e-7 | 1e-7 | Running sums vs. fresh windowed pass |
| RSI | from-scratch Wilder | < 1e-9 | 1e-9 | Exact against Wilder's own definition |
| RSI | `ta.momentum.RSIIndicator` | < 1e-6 after 500 bars | 1e-6 | Converges; different seeding |
| Heikin Ashi | batch recursion | < 1e-9 | 1e-9 | Exact |
| Realised vol | `pandas.rolling().std(ddof=0)` | < 1e-10 | 1e-10 | Exact |
| ATR | from-scratch Wilder | < 1e-9 | 1e-9 | Exact |
| Parkinson | batch numpy | < 1e-9 | 1e-9 | Exact |
| Garman–Klass | batch numpy | < 1e-9 | 1e-9 | Exact |
| EWMA vol | RiskMetrics recursion | < 1e-9 | 1e-9 | Exact |

Fixture: 5,000-bar seeded geometric random walk with a volatility regime change
at the midpoint, plus the committed real AAPL replay bars as a cross-check.

**Two documented definitional differences**, tested as convergence rather than
hidden under a loose tolerance:

- **RSI seeding.** Wilder's original definition seeds the average gain/loss with
  a *simple* mean of the first `period` changes; `ta` seeds with a plain
  recursive EMA. Both are in wide use. This implementation follows Wilder,
  which is the definition the indicator is named for. The two converge as
  `(1 − 1/14)ⁿ`; the test asserts exactness against a Wilder reference and
  convergence against `ta` after 500 bars.
- **MACD signal seeding.** `ta` masks the first 25 MACD values to NaN and starts
  its signal EMA at bar 25. A streaming operator cannot retroactively mask
  values it has already emitted, so it seeds at bar 0. Measured convergence:
  1.8e-3 at 35 bars → 6.4e-5 at 50 → 9.1e-10 at 100 → 5.9e-14 at 150.

---

## Replay fault injection — claim C-07

**Script:** `python -m services.ingest.pacer` via `tests/ingest/test_pacer.py`

Measured on the committed replay fixtures (1,047 real bars, AAPL/MSFT/NVDA,
5-minute, 5-day) at `speed_factor=60`, `max_gap_s=30`:

| Requested | Injected | Observed disorder | Arrival inversions |
|---|---:|---:|---:|
| 5% out-of-order, 2% late, lateness budget 30 s | 45 (4.3%) | 63 events | 59 |
| 5% out-of-order, 2% late, lateness budget 5 s | 0 (0.0%) | 18 events | 18 |

The second row is not a failure — it is the harness reporting honestly. At
`speed_factor=60`, 5-minute bars arrive 5 seconds apart, so no delay can
reorder an event within a 5-second lateness budget without also making it late.
The generator declines to apply an ineffective delay, logs a warning naming the
cause and the remedy, and `schedule_stats()` prints achieved-vs-requested. An
earlier version flagged all 45 events as out-of-order while they arrived in
perfect order; see `docs/CLAIMS_AUDIT.md` progress log.

---

## HAT adaptation to a regime shift — claims C-12, C-13

**Script:** `python -m benchmarks.residual_adaptation`

6,000-tick synthetic series whose return-generating rule inverts at tick 3,000
while noise volatility rises 2.5x. 5,899 residuals produced.

| Window | n | mean abs residual | variance | noise floor | excess over floor |
|---|---:|---:|---:|---:|---:|
| pre-shift (steady) | 1,000 | 0.000641 | 6.557e-07 | 6.400e-07 | 1.567e-08 |
| post-shift (impact) | 150 | 0.001941 | 6.155e-06 | 4.000e-06 | 2.155e-06 |
| post-shift (adapting) | 850 | 0.001578 | 3.910e-06 | 4.000e-06 | 0.000e+00 |
| post-shift (recovered) | 1,999 | 0.001627 | 4.009e-06 | 4.000e-06 | 9.258e-09 |

- **Variance spike at shift: 9.39x** (raw variance, impact vs. pre-shift) — the
  signal a drift detector keys on.
- **Excess-variance recovery: 232.80x** (excess over the noise floor, impact vs.
  recovered) — the model re-learned the inverted relationship, returning to an
  excess of 9.3e-9 against a pre-shift 1.6e-8.

Run: git `20a8ec0-dirty` · Windows 11 (AMD64) · Python 3.12.2 · 2026-08-28T17:01:57Z
Raw: `benchmarks/results/20260828T170157Z-residual-adaptation.json` (+ `.png`)

### A measurement trap worth recording

The first version of this benchmark measured adaptation as *raw residual
variance returning to its pre-shift level*, and reported "no adaptation" — a
recovery ratio of 1.18x. That verdict was wrong, and the model was fine.

The injected shift raises noise volatility 2.5x, so the irreducible noise floor
rises 6.25x with it. Raw residual variance therefore **cannot** return to its
pre-shift level however well the model adapts; the recovered variance of
4.009e-06 was already within 0.2% of the new floor of 4.000e-06, i.e. the model
had converged essentially perfectly.

Measuring excess variance *over the regime's own noise floor* removes the
confound and shows the real behaviour. The general point: when a regime change
alters the noise level as well as the relationship, any metric anchored to
pre-change absolute error will understate adaptation.

---

## Not yet measured

| Report claim | § | Stated | Why not measured |
|---|---|---|---|
| Pathway update latency | 6.1 | 7–12 ms | Needs Pathway running; unavailable on Windows |
| HAT prediction latency | 6.1 | 3–5 ms | Phase 4 built, but end-to-end stage latency needs Pathway |
| Drift detection latency | 6.1 | 5–8 ms | Phase 5 not built |
| Agent response latency | 6.1 | 1.5–2.0 s | Phase 8 not built |
| Directional accuracy | 6.2 | 58–63% | Needs `benchmarks/accuracy.py` (Phase 11) with prequential eval + majority-class and random baselines |
| Drift sensitivity | 6.2 | 0.85 | Phase 5 not built; metric undefined in report |
| Drift false-positive rate | 6.2 | 0.12 | Phase 5 not built; metric undefined in report |
| ROUGE-L | 6.3 | 0.65 | Phase 11 not built; no reference set exists |
| METEOR | 6.3 | 0.75 | Phase 11 not built; no reference set exists |
| Semantic similarity | 6.3 | 0.90 | Phase 11 not built; no reference set exists |

Three definitional problems in §6 need fixing in the report regardless of what
these benchmarks eventually return; they are recorded in
`docs/REPORT_CORRECTIONS.md` Category B:

1. §6.1 gives ranges, not percentiles. "7–12 ms" says nothing about the tail.
2. §6.2 gives accuracy with no baseline and no statement that evaluation is
   prequential.
3. §6.3 gives scores against an undisclosed reference set.
