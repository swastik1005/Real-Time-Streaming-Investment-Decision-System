# Real-Time Streaming Data Pipeline

A streaming system that ingests live market data over WebSockets, transforms every
event as it arrives, feeds a model that learns continuously, and raises an alert
when that model starts to degrade — with a dashboard and an HTTP API on top.

<p align="center">
  <img alt="Python" src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-async_API-009688?logo=fastapi&logoColor=white">
  <img alt="Tests" src="https://img.shields.io/badge/tests-335_passing-success">
  <img alt="License" src="https://img.shields.io/badge/License-Apache_2.0-blue">
</p>

## Maintainer

[Swastik Mantri](https://github.com/swastik1005)

The whole thing runs from a clean clone with nothing installed but Python. No
Docker, no JVM, no separate database process — the message broker and the
document store both have local, file-backed implementations that satisfy the same
interfaces a distributed deployment would.

```bash
make setup && make seed && make dev     # dashboard on :3000, API on :8000
make demo                               # in a second terminal: full scripted run
```

---

## Quick start

**Requirements:** Python 3.11+ and an internet connection for the initial data
download. That's it.

```bash
git clone https://github.com/swastik1005/Real-Time-Streaming-Investment-Decision-System.git
cd Real-Time-Streaming-Investment-Decision-System

make setup      # create a venv, install dependencies, write .env from the template
make seed       # download historical data, build the working set
make dev        # start the pipeline, the API on :8000, the dashboard on :3000
```

`make preflight` reports every dependency it found, every one it didn't, and
which implementation it selected for each pluggable component — run it first if
something looks wrong.

In a second terminal, `make demo` drives a complete run and prints a numbered
transcript of what happened: build the working set, ingest supporting documents,
stream events through the pipeline, produce a leaderboard, raise an alert,
explain the alert, and write a PDF. It exits non-zero if any stage produces
nothing, so a silently empty run fails loudly instead of looking successful.

---

## How it works

```
  live WebSocket feed ─┐
                       ├─→ event bus ─→ pipeline ─→ ┬─→ transforms ─→ features
  paced replay from ───┘   (durable,                ├─→ model: predict, then learn
  recorded data            append-only)             └─→ monitor: has error drifted?
                                                             │
                                       dashboard :3000 ←── HTTP API :8000 ←── alerts
                                                             │
                                                    LLM explanation → PDF report
```

**Ingestion.** Live feeds deliver individual transactions; the transforms
downstream need fixed-interval summaries, so an aggregator batches transactions
into intervals and flushes each one exactly once. A separate calendar module
knows when the venue is open, so a feed that is quiet at 3am is reported as
*closed* rather than *broken* — those two look identical from the socket and
conflating them is the failure mode this exists to prevent. Reconnects use
exponential backoff with jitter.

**The event bus.** A durable append-only log. Each record is a length-prefixed
frame — offset, key length, value length, timestamp, CRC32 checksum, then the key
and value bytes. Consumer groups track their offsets in a separate file, so a
consumer that dies mid-stream resumes where it stopped instead of replaying from
zero or skipping ahead. Partition assignment uses `zlib.crc32`, not Python's
built-in `hash()`, because `hash()` is randomly seeded per process and would send
the same key to different partitions across restarts.

**Transforms.** Five stateful transforms, each updating in fixed work per event
rather than recomputing over a trailing window. Their per-event cost is flat as
history grows — measured at 1.07x across a 100x increase in stored history. Each
is checked against an established reference library to confirm the incremental
rewrite didn't change the math.

**The model.** Updates on every event, so it adapts continuously rather than being
retrained on a schedule. Predictions are made before their label exists, and a
label is only learned from once its interval has closed; the data structure
raises an exception if a label's timestamp isn't strictly after its prediction's,
so look-ahead leakage can't slip in unnoticed.

**Self-monitoring.** Prediction errors feed a sliding-window detector running two
statistical tests against an earlier window. When the error distribution changes
shape, the system raises an alert saying its own model is degrading. The alert
threshold is derived from the window size and bin count rather than hardcoded —
two samples from the *same* distribution don't have zero divergence, so a fixed
constant is correct at one configuration and badly wrong at another.

**Explanation and reporting.** An alert can be escalated to an LLM, which is given
retrieved source documents and required to cite them. Four providers sit behind a
failover chain; if all of them fail, the request errors rather than returning
something plausible.

---

## Design: interfaces and implementations

Four components are defined as interfaces, with the concrete choice made in one
place (`services/config.py`) from environment variables. Nothing else in the
codebase imports a concrete implementation.

| Interface | Implementations | Selected by |
| --- | --- | --- |
| Event bus | Local append-only log (file-backed) | `EVENT_BUS` |
| Document store | Local flat-file store; MongoDB | `DOCUMENT_DB` |
| Market feed | Paced replay; Yahoo, Finnhub, Alpaca WebSockets | `MARKET_SOURCE` |
| LLM provider | Groq, OpenRouter, Gemini, OpenAI, offline | `LLM_PROVIDER` |

> [!NOTE]
> **The Kafka bus adapter is not implemented.** `services/config.py` imports
> `services.bus.kafka_bus` when `EVENT_BUS=kafka`, and that module does not
> exist — selecting it raises `ImportError` at startup. The interface and its
> contract test suite are written (which is why 15 tests skip without a live
> broker), but the adapter itself is unfinished. The feed and LLM interfaces are
> the ones with multiple working implementations today.

A check in `make verify` fails the build when a module imports across an
architectural seam, so the separation is enforced rather than merely intended.

### Other invariants the code enforces

- **Every event carries provenance** — a source, a key, an event timestamp, an
  ingest timestamp, and a process timestamp. IDs are derived deterministically
  from source, key, and timestamp, so replaying the same input twice is
  idempotent instead of duplicating.
- **Typed boundaries.** Pydantic models validate every boundary. Timestamps
  without a timezone are rejected at the edge rather than silently interpreted.
- **No silent fallbacks.** A degraded system looks degraded: if a live feed can't
  start, the fallback to recorded data is logged loudly and the dashboard shows
  `REPLAY`. If a dependency is down, the API returns an error with a reason
  instead of a plausible-looking empty response.
- **No fabricated values anywhere in the running system** — no random numbers
  standing in for real ones, no hardcoded metrics, no placeholder series in the
  dashboard. Anything that can't be measured is absent, not invented.

---

## Measured performance

Produced by `make bench-full`. Full detail, including hardware and library
versions, is in [`benchmarks/results.md`](benchmarks/results.md); rerun it and the
file regenerates.

| | Result |
| --- | --- |
| End-to-end throughput | 2,206–2,248 events/sec across 5 runs |
| Per-event latency | median 79 µs, p95 904 µs |
| Transform cost growth, 1K → 100K history | 1.07x (flat) |
| Transform bundle throughput | 58,752 events/sec |
| Monitor: detection of a 1σ shift | 100%, median delay 75 events |
| Monitor: false-positive rate | 5% (2 of 40 stationary series) |
| Test suite | 335 passed, 0 failed, 15 skipped, 23.9 s |

The measured section is in-process and CPU-bound; broker and network time are
excluded on purpose, since including them would measure the broker rather than
this code.

**What the numbers do not say.** The model's directional accuracy is 50.40% on a
held-out chronological split against a 53.41% majority-class baseline — it does
not beat naive baselines, and that's reported here rather than omitted. The
monitoring layer is the part that works, and it works precisely because it
watches error distributions instead of assuming the model is accurate.

---

## Testing

```bash
make test       # pytest
make verify     # tests + interface contract suites + import-boundary check
```

335 tests across 21 files. The 15 skips are the event-bus contract suite, which
needs a live Kafka broker.

One pattern worth singling out: `tests/bus/test_contract.py` is a single suite
that every event-bus implementation must pass, so a new adapter is verified
against the same behaviour rather than against tests written to fit it. When no
broker is reachable it skips with an explicit message — a skipped test that reads
as a pass is how a broken adapter survives review.

---

## Configuration

`make setup` writes `.env` from `.env.example`. Defaults run the whole system
locally with no external services and no API keys.

| Variable | Default | Purpose |
| --- | --- | --- |
| `RUNTIME_PROFILE` | `local` | `local` (no external services) or `compose` |
| `EVENT_BUS` | `local` | Bus implementation |
| `DOCUMENT_DB` | `monty` | `monty` (flat file) or `mongo` |
| `MARKET_SOURCE` | `replay` | `replay`, `yahoo_ws`, `finnhub_ws`, `alpaca_ws` |
| `BAR_SECONDS` | `30` | Aggregation interval for live feeds |
| `LLM_PROVIDER` | — | `groq`, `openrouter`, `gemini`, `openai`, `offline` |
| `API_PORT` / `WEB_PORT` | `8000` / `3000` | Listen ports |
| `DRIFT_WINDOW_SIZE` | — | Samples per monitoring window |

`yahoo_ws` is live and needs no API key. `finnhub_ws` and `alpaca_ws` need free
keys; `.env.example` links to the signup page for each. `.env` is gitignored —
never commit it.

### HTTP API

`/health`, `/health/pipeline`, `/metrics`, `/universe`, `/leaderboard`,
`/symbols/{symbol}/features`, `/symbols/{symbol}/residuals`, `/alerts`,
`/alerts/{alert_id}/explain`, `/analysis/run`, `/reports/{name}`, plus two
server-sent-event streams at `/stream/residuals` and `/alerts/stream`.

---

## Repository layout

```text
packages/schemas/       Pydantic models and provenance shared across services
services/
  ports/                Interface definitions (event bus, market feed)
  bus/                  Durable append-only log implementation
  db/                   Document store implementation
  ingest/               Feeds, interval aggregation, replay pacing, calendar
    sources/            WebSocket adapters and the selection factory
  pipeline/             Runner and the five incremental transforms
  ml/                   Online model, monitoring, alerting
  llm/                  Provider clients, failover router, caching
  agents/               Analysis orchestration and grounded explanation
  api/                  FastAPI application
  reports/              PDF generation
  selector/             Narrows the tradable set
web/                    Dashboard (static, no build step)
benchmarks/             Benchmark harness; results.md is generated
tests/                  335 tests, including per-interface contract suites
scripts/                dev.py, demo.py, preflight.py, boundary check
docs/                   Runbook, metrics, known mocks, claim audit
```

Roughly 11,800 lines of Python across 58 modules, plus 3,700 lines of tests.

---

## Domain context

The data is US equities: 5-minute open/high/low/close/volume records for 60
symbols, plus SEC filings and news headlines used as grounding for the
explanation step. The five transforms are standard technical indicators (RSI,
MACD, Bollinger Bands, Heikin-Ashi, realised volatility), and the model predicts
the direction of the next interval's return.

That choice matters mainly because it supplies a hard problem with real
properties: a genuine live feed with reconnects and closed-market gaps, events
that arrive out of order, a target that is close to unpredictable, and a natural
reason to care whether a model is still working. The engineering is not specific
to finance — the same pipeline shape applies to any high-rate event stream with a
model in the loop.

> [!IMPORTANT]
> This is a research and engineering project, not financial advice. The model does
> not beat naive baselines and is not intended to. Do not trade on its output.

This work started from the Inter IIT Tech Meet 14.0 end-term report
(`PS_3_EndTerm_Report.pdf`). [`docs/CLAIMS_AUDIT.md`](docs/CLAIMS_AUDIT.md) maps
each claim in that report to its implementation status, and
[`docs/REPORT_CORRECTIONS.md`](docs/REPORT_CORRECTIONS.md) records where the
report and the code disagree.

---

## Known limitations

- The Kafka bus adapter is not implemented; `EVENT_BUS=kafka` fails at startup.
- The MongoDB store is implemented but exercised here only against the flat-file
  engine.
- Yahoo's socket is a roughly 5-second snapshot feed, not a full transaction
  tape, so per-interval volume is often zero. This is reported, not hidden.
- The market calendar covers full-day closures but not half-days; on a half-day
  it reports the session open until the regular close while the feed has already
  gone quiet.
- The working set produced by the selection stage is not yet enforced downstream
  in the pipeline.
- `docs/MOCKS.md` lists every component that can run in a stubbed mode. Each one
  requires an explicit environment flag and logs a warning at startup.

---

## Legacy components

The repository also carries the original project's Docker-based stacks, which
predate the pipeline above and run independently of it. They are kept for
reference and are not part of `make dev`.

<details>
<summary><b>Kafka market stream</b> — 3-broker cluster, CoinGecko producer, Pathway consumer</summary>

Requires Docker Desktop or Engine, Compose v2, and 4 GB of memory.

```bash
docker compose up --build -d
docker compose logs -f producer consumer
docker compose down
```

Kafka UI runs on [localhost:8080](http://localhost:8080). The consumer writes
enriched events and per-symbol statistics to `consumer_output/`. Note that this
stack streams cryptocurrency prices and derives bid and ask from a randomised
spread around the mid, so those two fields are demonstration values — one of the
things the pipeline above was built to replace.

</details>

<details>
<summary><b>SEC filing pipeline</b> — EDGAR retrieval, XBRL parsing, MongoDB, Grafana/Loki</summary>

```bash
cd filingsPipeline
cp .env.example .env     # set SEC_USER_NAME, SEC_USER_EMAIL, MONGO_ROOT_PASSWORD
docker compose up --build -d
docker compose logs -f sec_pipeline
```

MongoDB on `localhost:27017`, Grafana on
[localhost:3000](http://localhost:3000) (note the clash with the dashboard —
don't run both), Loki on `localhost:3100`.

One-off batch instead of the daemon:

```bash
docker compose run --rm sec_pipeline --tickers AAPL,MSFT,GOOGL
```

SEC requests require a descriptive user agent identifying the application; these
are not API credentials. Follow the
[SEC fair-access guidance](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data).

</details>

<details>
<summary><b>Agno multi-agent research team</b> — six specialist agents over a Pathway document store</summary>

Has its own [setup guide](AgnoANDPathway/README.md).

```bash
cd AgnoANDPathway
cp .env.example .env     # add a Google AI Studio key as GEMINI_API_KEY
docker compose up -d mcp-server
docker compose --profile orchestrator run --rm agno-orchestrator
```

The MCP endpoint serves on `http://localhost:8123/mcp/`. Generated charts and
reports land in `AgnoANDPathway/output/` and are untracked. Several of its chart
helpers generate demonstration data rather than reading real series.

</details>

---

## Security and data hygiene

- `.env` files, API keys, credentials, logs, caches, databases, and generated
  output are gitignored. Never commit `.env`.
- Use a dedicated password before exposing any of the Docker stacks beyond
  localhost.
- Rotate any credential that has appeared in a log or a committed file.
- Review generated filings and market data before redistributing them.

## License

[Apache License 2.0](LICENSE).
