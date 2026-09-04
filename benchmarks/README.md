# Benchmarks

One entry point produces every number in `results.md`.

```bash
make bench            # quick, ~1 min   (default)
make bench-full       # full,  ~4 min
```

or directly:

```bash
python -m benchmarks.run                      # quick
python -m benchmarks.run --full               # full
python -m benchmarks.run --suite model drift  # a subset
```

Output:

- `benchmarks/results.md` — human-readable, overwritten each run
- `benchmarks/results/<timestamp>-bench.json` — raw, kept

Both record the git SHA, hardware, library versions and config, so any number
traces back to the run that produced it.

---

## The rule

**Nothing is invented, rounded up, or extrapolated.** A quantity that could not
be measured is `None` and renders as `—`, never as `0`. A suite that fails is
reported as failed with its exception; it is never skipped silently or
substituted with a previous run's value.

Timing suites repeat and report **min–max ranges**, because a single run is a
sample of one.

---

## The test set

Built by `benchmarks/testset.py` from the OHLCV CSVs committed at
`data/replay/`.

| | |
|---|---|
| Source | Yahoo Finance, 5-minute bars, fetched via `services/ingest/fetch_history.py` |
| Size | **22,560 bars**, 60 US equities, 376 bars per symbol |
| Span | 2026-08-24 → 2026-08-28 (5 trading days) |
| Split | **Temporal, per symbol**, 70 / 30 |
| Train | 15,780 bars (first 263 per symbol) |
| Test | 6,780 bars (last 113 per symbol) |

**Why temporal and not random.** Shuffling bars and holding out a random 30%
leaks the future into the past — the model would train on bar *t+1* and be
scored on bar *t*. For a time series the only sound hold-out is chronological.

**Why per symbol.** Each symbol gets its own model instance (a shared model
would learn a blend of unrelated return distributions), so each gets its own
split at the same fractional boundary.

The split is fully deterministic: no shuffling, no sampling, no RNG. The CSVs
are committed, so the same code yields the same split on any machine.

To rebuild the underlying data (changes the numbers — it fetches a fresh
window):

```bash
python -m services.ingest.fetch_history \
  --symbols AAPL,MSFT,NVDA,... --interval 5m --period 5d
```

---

## The suites

### 1. `indicators` — per-tick cost and the O(1) claim

Updates a 5-indicator bundle (RSI, MACD, Bollinger, Heikin-Ashi, volatility)
at increasing history depths (1k → 50k, or 100k in full mode) and reports
per-tick cost at each.

The point is the **growth factor**: if per-tick cost is flat as history grows,
the operators are genuinely incremental. An implementation that re-scanned its
window would grow roughly 50–100× across this range.

Uses a seeded synthetic random walk, not the real fixture — 376 bars per symbol
is far too short to show whether cost grows with history.

### 2. `model` — directional accuracy against baselines

Scores the sign of the Hoeffding Adaptive Tree's next-bar return prediction,
in two modes:

- **hold-out** — only the last 30% of each symbol is scored. Nothing scored was
  seen before it was predicted. The conservative number.
- **prequential** (test-then-train) — the standard streaming-ML protocol: every
  bar is predicted before being learned from. Uses more of the data.

Reported against **three baselines**, because directional accuracy alone is
uninterpretable:

- **majority** — always predict the more common direction for that symbol
- **persistence** — predict the previous bar's direction
- **random** — 50%

Leakage is structurally prevented: `Residual` raises if a label's timestamp is
not strictly after its prediction's.

> Directional accuracy on 5-minute equity returns is near-random in the
> literature. A result near 50% with no lift over baselines is the expected,
> honest outcome — see `results.md` for what this actually measured.

### 3. `drift` — sensitivity, false-positive rate, detection delay

Uses **injected** regime shifts because ground truth is required: real market
data carries no label saying "the distribution changed here", so sensitivity
measured on it would be unfalsifiable.

- **Sensitivity** — fraction of trials containing an injected shift where an
  alert fired within 400 bars of the shift point
- **False-positive rate** — per *trial*, over fully stationary series. Per trial
  rather than per test, because one spurious episode is what an operator
  actually experiences
- **Detection delay** — bars between the shift and the first qualifying alert,
  over detected trials only

Magnitudes are in units of the pre-shift standard deviation.

### 4. `pipeline` — end-to-end throughput and per-stage latency

Drives real committed bars through indicators → HAT predict/learn → drift
detector, timing each stage separately.

**Scope:** in-process compute only. Bus and network I/O are excluded — those
are measured by the live producer against a real feed. This is the analytics
cost, not a full system-latency figure.

The `max` column includes first-call and GC outliers; the **median and p95** are
the representative numbers.

### 5. `tests` — suite count and pass rate

Runs `pytest` and reports what it actually says, including failures. The 15
skips are the Kafka adapter contract, which needs a live broker.

---

## Reproducibility

| | |
|---|---|
| Seeds | Fixed: `20260829` for synthetic walks, per-arm derived seeds for drift |
| Input | The committed CSVs — pinned, not re-fetched |
| Config | Thresholds and window sizes logged into every result |
| Environment | git SHA, OS, CPU count, Python/numpy/scipy/river versions recorded |
| Repeats | 3 (quick) or 5 (full) per timing suite |

Two runs on the same machine and commit will agree on accuracy and drift
figures exactly (no RNG in the split; seeded RNG in the injections). Timing
figures will vary with machine load — which is why they are reported as ranges.
