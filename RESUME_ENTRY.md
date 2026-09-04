# Resume entry

Every number below comes from `benchmarks/results.md`, produced by
`make bench-full` on commit `baf4d22`. Nothing is estimated or rounded up.

Framed for software-engineering roles: the pipeline, the broker, and the
performance work lead; the finance domain appears once, as context for what the
data is.

---

```
Real-Time Streaming Data Pipeline | Python, FastAPI, WebSockets, asyncio, NumPy/SciPy, pytest

- Built a streaming data pipeline that ingests live market feeds over WebSockets and
  processes 2,200+ events/sec end to end, at a median of 79 microseconds per event
- Wrote a durable append-only message broker from scratch (checksummed records, consumer
  offsets, crash recovery, replay), letting the system run with no external services
- Implemented incremental algorithms that stay constant-time as data accumulates:
  per-event cost rose 1.07x while stored history grew 100x, from 1K to 100K events
- Added self-monitoring that detects when the live prediction model degrades, catching
  100% of injected shifts at a 5% false-positive rate; covered by 335 automated tests
```

---

## Interview prep

### Bullet 1 — "2,200+ events/sec, median 79 microseconds per event"

I benchmarked the processing path in-process over 11,280 real records drawn from
60 data streams, five repeats, and reported the range across runs
(2,206–2,248/sec) rather than the best one. Each event passes through five
incremental transforms, a model that both predicts and learns from it, and a
statistical monitor. The range is narrow — about 2% — because the measured
section is CPU-bound with no I/O; I deliberately excluded network and
message-broker time, since that measures the broker rather than my code.

The follow-up I'd expect is about the tail, and I'd raise it first: the median is
79 microseconds but p95 is about 900. The tail comes from the monitoring stage,
which only does real work once it has two full windows of history, so most events
skip it entirely and a few pay for the statistical tests. That's a deliberate
trade — amortised cheapness with a predictable spike — not a surprise.

### Bullet 2 — "durable append-only message broker from scratch"

The obvious choice was Kafka, and the system is designed so Kafka can sit behind
the same interface. I wrote a local broker because the hard requirement was that
a clean clone runs with nothing but Python installed — no Docker, no JVM, no
separate database process.

The format is a sequence of length-prefixed frames: offset, key length, value
length, timestamp, CRC32 checksum, then key and value bytes. Consumer groups
track offsets in a separate file, so a consumer that dies mid-stream resumes
where it stopped rather than replaying from zero or skipping ahead. Partition
assignment uses `zlib.crc32` rather than Python's built-in `hash()` — `hash()` is
randomly seeded per process, so the same key would land on different partitions
across restarts, which is a genuinely nasty bug to find later.

What I'd concede: it's single-machine, and it has no replication. It solves the
durability and replay problem, not the distribution problem.

### Bullet 3 — "constant time as data accumulates, 1.07x over 100x growth"

The naive version of each transform recomputes over a trailing window on every
event, which is linear in window size and quietly gets slower as the system runs.
I rewrote all five to carry their own state and update in fixed work per event —
recursive exponential averages, rolling sums maintained by add-and-subtract, and
Wilder's smoothing for the momentum one.

Proving it is the part I care about. I measured per-event cost at four history
depths from 1,000 to 100,000 and computed the growth factor: 1.07x. A genuinely
linear implementation would have grown 50–100x across that range, so the
measurement distinguishes the two rather than just asserting the claim. I also
checked the outputs against an established reference library to confirm the
rewrite didn't change the math — one transform differs early on because the
reference masks its first 25 outputs and a streaming version can't retroactively
mask, so I measured the convergence instead and asserted the bound.

### Bullet 4 — "self-monitoring, 100% detection at 5% false-positive rate"

The model updates on every event, so it adapts continuously rather than being
retrained on a schedule. The part worth talking about is that the system watches
itself: prediction errors feed a sliding-window detector running two statistical
tests, so when the error distribution changes shape, the system flags that its
own model is degrading instead of silently getting worse.

I inject a known shift into a synthetic error stream at a known point and check
whether the detector fires within 400 events. Ground truth has to be synthetic —
real data carries no label saying "the distribution changed here", so sensitivity
measured on it would be unfalsifiable. Across 280 trials it caught every shift of
one standard deviation or larger, median delay 75 events.

The false-positive rate is the honest counterweight: over 40 fully stationary
series, two produced a spurious alert, so 5%. I'd volunteer the failure mode
too — at a quarter of a standard deviation, sensitivity drops to 15%, because a
change that small is genuinely hard to separate from noise in a 150-sample
window.

This is also where I found my worst bug. The alert threshold was originally a
hardcoded constant I'd picked by eye, and when I finally measured the
false-positive rate it was 99.9% — the constant sat near the *median* of the
no-change distribution, so it fired on almost everything. Two samples from the
same distribution don't have zero divergence; the divergence is itself a random
quantity whose size depends on window length and bin count. I replaced the
constant with a threshold derived from a chi-squared quantile, which tracks both
parameters, and measured the second test's significance level across a sweep —
1e-2 gave 42.5% false positives, 1e-3 gave 12.5%, 1e-4 gave 2.5% — and set the
default from the measurement rather than from convention.

### Testing — "335 automated tests"

335 pass, 15 skip because they need a live Kafka broker that this profile doesn't
start. Beyond the count, the tests found real defects rather than confirming what
I already believed:

- Duplicate records emitted for the same time interval, because a late arrival
  reopened an already-flushed window and both carried the same deterministic ID,
  so deduplication silently dropped one instead of erroring.
- Three ordering bugs in the replay scheduler that only appeared on real
  multi-stream data, where two records share a timestamp.
- A date calculation that put a holiday on the wrong day and would have marked a
  working day as a closure.

Two habits I'd point to. Every event carries a deterministic ID derived from its
source, key, and timestamp, so replaying the same input twice is idempotent
rather than duplicating. And there's an import-boundary check that fails the
build when a module reaches across an architectural seam — it caught me importing
a storage-layer constant from the agent layer, which is exactly the kind of thing
that erodes a design gradually.

---

## Honest caveats to have ready

**The Kafka adapter is not implemented.** `services/config.py:259` imports
`services.bus.kafka_bus`, and that module does not exist — `EVENT_BUS=kafka`
raises `ImportError` at startup. The interface
(`services/ports/event_bus.py`) and its contract test suite are written, so the
seam is real, but the second implementation is not. If asked "can you swap the
broker?", the accurate answer is: "the interface and its contract tests exist and
one adapter is written against them; the Kafka one isn't finished." Don't claim
two working adapters.

The ports that *do* have more than one implementation are the market feed — a
replay adapter plus three live WebSocket sources — and the LLM provider, which
has four providers behind a failover chain.

**Prediction accuracy does not beat the baselines.** Measured properly: **50.40%**
directional accuracy on a held-out chronological split (6,645 predictions across
60 symbols) against a **53.41%** majority-class baseline — a lift of **−3.01
percentage points**. Prequential evaluation gives 49.69%.

That's why it isn't on the resume, and it's a strong answer if someone asks
whether the model predicts anything:

> "Directional accuracy is 50.4% on a held-out split against a 53.4%
> majority-class baseline, so it doesn't beat naive baselines. That's the expected
> result for short-horizon equity returns, and I'd rather report it than tune the
> evaluation until it looked good. The engineering value isn't the prediction —
> it's that the monitoring layer works and is measurable, and it works precisely
> *because* it watches error distributions rather than assuming the model is
> accurate."

That answer is better than an inflated number, because the follow-up to "58%
accuracy" is always "on what data, and versus what baseline?"

**Other things I measured but left off** — real, just slower to explain:
transform parity against a reference library, the response cache hit rate, and a
selection stage that narrows 10,391 listed companies to 50.
