# Runbook

For someone with a clean clone and 15 minutes before a demo.

---

## 1. Prerequisites

**Minimum — this is genuinely all you need.** No Docker, no JVM, no Node, no
MongoDB server.

| Requirement | Version | Note |
|---|---|---|
| Python | 3.11+ | 3.12 is what this was built and tested on |
| Internet | — | for the SEC listing, market history and news; cached after first fetch |

**Optional, for richer paths**

| Requirement | Unlocks |
|---|---|
| Docker + Compose | `make up` — the full container profile |
| JDK 11+ | `scripts/dev/kafka_local.sh` — a native Kafka broker, no container |
| `mongod` on PATH | `DOCUMENT_DB=mongo` instead of the on-disk montydb engine |
| A **free** Groq or OpenRouter key | Real generated narrative instead of extractive offline text |

Run `python scripts/preflight.py` at any time: it prints every dependency,
whether it is present, which adapter that selects, and what to install for the
richer path.

---

## 2. Clone to running dashboard

```bash
git clone <repo> && cd Real-Time-Streaming-Investment-Decision-System

make setup                     # venv, dependencies, .env from .env.example
# edit .env: set SEC_USER_AGENT="Your Name your@email.com"   (SEC requires it)

make seed                      # market history + filings/news + build the universe
make dev                       # bus + pipeline + API :8000 + dashboard :3000
```

Then, in a second terminal:

```bash
make demo                      # scripted end-to-end run
```

Open **http://127.0.0.1:3000**.

### The three paths

| Path | Command | What changes |
|---|---|---|
| **Local (default)** | `make dev` | On-disk log bus, montydb, offline LLM. Nothing to install. |
| **Local + native services** | `scripts/dev/kafka_local.sh`, then `EVENT_BUS=kafka make dev` | Real Kafka and/or `DOCUMENT_DB=mongo`. Needs a JDK / mongod. |
| **Full compose** | `make up` | Everything in containers. Needs Docker. |

Per-port overrides work independently, so a hybrid is one variable away:

```bash
EVENT_BUS=local DOCUMENT_DB=mongo LLM_PROVIDER=gemini make dev
```

---

## 3. What a working demo looks like

Timings are from a 5-symbol replay at `--speed 400` on a laptop.

| When | What you should see |
|---|---|
| immediately | Status bar reads `LOCAL · LOCAL BUS`; an amber banner if the LLM is in offline mock mode |
| ~2 s | `EVENTS` pill climbing; **Live Board fills** — this is the first panel to move |
| ~5 s | RSI / MACD / Bollinger columns populate as indicators warm up |
| ~10 s | `RESIDUALS` pill climbing; the **residual ribbon** starts drawing a live trace |
| ~30–60 s | **Drift alert fires on the injected symbol** (AAPL by default); its row gets a red left border and a red tick drops onto the ribbon |
| on demand | "Explain" → justification with cited `doc_id` chips; "Run multi-agent analysis" → five parallel spans, then a PDF |

Artifacts land in:

- **PDF** → `out/<SYMBOL>_<run_id>.pdf`, also at `http://127.0.0.1:8000/reports/<file>`
- **Bus segments** → `data/bus/market.ticks/partition-*.log`
- **Documents / residuals / alerts** → `data/store/`
- **Service logs** → `logs/api.log`, `logs/web.log`

A successful `make demo` ends with `DEMO COMPLETE`. It exits non-zero if any
stage produced nothing, so an empty demo fails loudly rather than looking fine.

---

## 4. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `make dev` → "address already in use" | A previous run is still holding 8000/3000 | Windows: `Get-NetTCPConnection -LocalPort 8000,3000 -State Listen \| ForEach-Object { Stop-Process -Id $_.OwningProcess -Force }`. Unix: `lsof -ti:8000,3000 \| xargs kill`. Or change `API_PORT` / `WEB_PORT` in `.env`. |
| Dashboard shows **API UNREACHABLE** | API not up, or a port mismatch | Check `curl localhost:8000/health` and `logs/api.log`. The page derives the API URL from its own origin with the port swapped to 8000. |
| Board stays empty | No ticks published yet | `make dev` only starts the consumer. Run `make demo`, or `python -m services.ingest.replay --symbols AAPL,MSFT --speed 120`. |
| Everything shows `—` | Indicators have not warmed up | Bollinger needs 20 bars, the HAT needs `HAT_MIN_SAMPLES` (default 40). `—` means *not yet measured* and is never faked with a zero. |
| **Drift never fires** | Not enough residuals, or the window is too wide | Each symbol needs `2 × DRIFT_WINDOW_SIZE` residuals. The Alerts view prints exact progress (`AAPL: 118/160 residuals buffered`). Add `--inject-drift AAPL:0.55`, or lower `DRIFT_WINDOW_SIZE`. |
| **Drift fires constantly** | Window too small for the test to have power, or thresholds overridden | Leave `kl_threshold` unset so it is calibrated from window size and bin count. `DRIFT_WINDOW_SIZE=80` was chosen by measurement: at 60 nothing fires, at ≥100 uninjected symbols false-positive. |
| `dropped_events_total > 0` | Events arrived past the event-time lateness budget | Raise `ALLOWED_LATENESS_S` (default 900 s = 3 bars of 5-minute data) or lower `--speed`. This is real data loss and the dashboard shows it in red. |
| `STAGE LAG` reads tens of seconds | Replay is out-running the pipeline | Expected at `--speed 400`: the replay publishes ~250 ev/s while the pipeline processes ~10–25 ev/s, so it is genuinely behind. Use `--speed 60` for a realistic figure. The number is real, not a config constant. |
| Alerts always `unexplained` | Nothing retrievable to cite | Run `python -m services.ingest.documents --symbols AAPL,MSFT`. An uncited explanation is rejected by design — see `services/agents/justify.py`. |
| Fundamental / Research agents `unavailable` | Same cause | As above. They report unavailable rather than inventing content. |
| Selector: "could not fetch the SEC listing" | `SEC_USER_AGENT` unset, or no network | Set `SEC_USER_AGENT="Name email@example.com"` in `.env`. The selector will not fall back to a hardcoded ticker list. |
| `/universe` 404 after running the selector | montydb cross-process staleness | Already handled via `read_fresh`. If it recurs, restart the API — a long-lived montydb client does not see another process's writes. |
| PDF has no chart | Fewer than 5 feature points for that symbol | Let the replay run longer before triggering analysis. |
| Narrative text starts `[offline mode …]` | `LLM_PROVIDER=offline` | Working as intended — it is a mock and says so. Set `GROQ_API_KEY` (free) and `LLM_PROVIDER=groq`. |
| `LLM_PROVIDER=groq but GROQ_API_KEY is not set` | Provider chosen without its key | The error names the signup URL. Set the key or go back to `offline`. |
| Vendor returns 404 on the model | Model id retired | Set `GROQ_MODEL` / `OPENROUTER_MODEL` to a current id. The error names the model, so this is not an auth problem. |
| Live source publishes 0 bars | Market closed, or all symbols idle | Expected outside 13:30–20:00 UTC on weekdays. Use `BTC-USD,ETH-USD` for a feed that runs continuously. The producer prints the next open. |
| Live bars have `O==H==L==C` | `BAR_SECONDS` too short for the feed's cadence | Yahoo updates every ~5–6s. Raise `BAR_SECONDS` to 30+ so a bar spans several snapshots. |
| Live bars show `V=0` | Yahoo's `day_volume` did not change in the window | Genuine limitation of this feed, reported rather than invented. Use `finnhub_ws`/`alpaca_ws` for real per-trade size. |
| `LIVE SOURCE UNAVAILABLE` banner | Missing key or vendor unreachable | The system fell back to CSV replay and said so. Fix the key, or pass `--no-fallback` to fail instead. |
| Frequent `FAILED OVER` in the log | Free-tier rate limits | Expected, and visible by design. Add a second provider key, or lean on the reasoning cache by re-running the same analysis. |

---

## 4b. Turning off the LLM mock (free)

Out of the box `LLM_PROVIDER=offline`, which is a declared mock: it extracts
lines from retrieved documents and prefixes them `[offline mode ...]`. Every
number, chart, residual and cited `doc_id` is still real pipeline output; only
the connective prose is mechanical.

Two providers serve Qwen models at no cost:

| Provider | Key from | Default model |
|---|---|---|
| **Groq** (fastest) | https://console.groq.com/keys | `qwen/qwen3.8-27b` &nbsp;*(verified live)* |
| **OpenRouter** | https://openrouter.ai/keys | `qwen/qwen3-8b:free` &nbsp;*(not verified)* |

Model ids drift. If one 404s, the error lists the ids your key can actually
see, so the fix is copy-pasteable:

```
groq has no model 'qwen/qwen3-32b' (404). Set GROQ_MODEL to a current id.
Models this key can see: allam-2-7b, groq/compound, groq/compound-mini,
openai/gpt-oss-120b, openai/gpt-oss-20b, qwen/qwen3.6-27b, qwen/qwen3.8-27b.
```

```bash
# in .env
GROQ_API_KEY=gsk_...
LLM_PROVIDER=groq
```

Restart `make dev`. The amber "offline mock mode" banner disappears and the
`LLM` pill shows the active provider.

**Set a second key if you can.** Every provider with a key joins the failover
chain, cheapest first. Free tiers rate-limit readily, and with only one key a
429 fails the request; with two it becomes a visible failover — counted on
`/health`, shown in the dashboard banner.

```bash
GROQ_API_KEY=gsk_...
OPENROUTER_API_KEY=sk-or-...
LLM_PROVIDER=groq          # chain: groq -> openrouter
```

Model ids drift as vendors retire models. Override with `GROQ_MODEL`,
`OPENROUTER_MODEL`, `GEMINI_MODEL` or `OPENAI_MODEL`. A 404 is reported with
the model name so it is not mistaken for an auth failure.

---

## 4c. Live market data

The pipeline reads from a **market source port**, so live feeds and CSV replay
are interchangeable. `MARKET_SOURCE` picks one.

| Source | Key needed | Status |
|---|---|---|
| `replay` | none | Default. Paces historical CSVs. Deterministic, always works. |
| `yahoo_ws` | **none** | **Verified live.** Yahoo's public websocket via `yfinance`. |
| `finnhub_ws` | `FINNHUB_API_KEY` | Built, **not verified** — no key was available. Free tier ~50 symbols. |
| `alpaca_ws` | `ALPACA_API_KEY` + `ALPACA_SECRET_KEY` | Built, **not verified**. Free tier is IEX-only, a real but partial view of US volume. |

```bash
# live, no key required
MARKET_SOURCE=yahoo_ws make dev

# or as a one-off producer against a running `make dev`
python -m services.ingest.live --symbols AAPL,MSFT --bar-seconds 30
python -m services.ingest.live --symbols BTC-USD,ETH-USD --duration 60 --dry-run
```

### Trades are aggregated into bars

Live feeds stream **trade prints**; the indicators consume **OHLC bars**. The
producer aggregates trades into `BAR_SECONDS` bars rather than mapping a
vendor's session `day_high`/`day_low` onto each tick — doing that would stamp
an identical "range" on every event of the day and make ATR, Parkinson and
Garman–Klass read a constant unrelated to the bar.

Bars close **on the clock**, not on the next trade, so an illiquid symbol's bar
is not delayed by the gap between its prints.

### Yahoo's feed, measured

Worth knowing before you tune anything:

* It is a **~5–6 second snapshot feed**, not a full trade tape — roughly 5–6
  messages per symbol per 30 seconds.
* `BAR_SECONDS` under ~15 therefore collapses to `open == high == low == close`.
  The default of 30 gathers ~6 snapshots and gives a bar with genuine range.
* `day_volume` is a running cumulative total that barely moves over short
  windows, so per-bar volume is frequently **0**. That is reported honestly
  rather than invented; do not read it as "no trading occurred".

### Closed markets

An equity feed outside the session is **correctly silent**, and that is a
different state from a dead connection. The producer stays connected, reports
the session and the next open, and publishes nothing:

```
session : market closed — next open Mon 13:30 UTC (in 56.3h)

NOTE: 2 equity symbol(s) will be SILENT until the session opens.
      This is correct, not a fault.
```

For a live feed at any hour, use crypto: `BTC-USD`, `ETH-USD` trade
continuously. The session calendar covers US market holidays and DST, but
**not half-days** — on the early closes around Thanksgiving and Christmas it
reports the session open until 16:00 ET while the venue shut at 13:00, and the
feed simply goes quiet early.

### Reconnects and rate limits

* Capped exponential backoff with jitter, so a vendor that just restarted is
  not hit by every client in lockstep.
* Backoff resets only after a connection survives 30 seconds — a server that
  accepts then immediately drops must not produce a hot reconnect loop.
* Subscriptions are sent in batches of 20 with a pause, to stay under
  per-second message caps on free tiers.
* Reconnect counts appear in `SourceStatus` and on `/health`.

---

## 5. Configuration

Everything is in `.env` (copied from `.env.example`).

| Variable | Default | Meaning |
|---|---|---|
| `RUNTIME_PROFILE` | `local` | `local` or `compose`; sets per-port defaults |
| `EVENT_BUS` | `local` | `local` (on-disk log) or `kafka` |
| `DOCUMENT_DB` | `monty` | `monty` (on-disk) or `mongo` |
| `MARKET_SOURCE` | `replay` | `replay`, `yahoo_ws` (live, no key), `finnhub_ws`, `alpaca_ws` |
| `BAR_SECONDS` | `30` | Bar interval for live sources. Under ~15 gives degenerate bars on Yahoo. |
| `FINNHUB_API_KEY` | — | Only for `finnhub_ws` |
| `ALPACA_API_KEY` / `ALPACA_SECRET_KEY` | — | Only for `alpaca_ws` |
| `LLM_PROVIDER` | `offline` | `offline` (mock), `groq`, `openrouter`, `gemini`, `openai` |
| `GROQ_API_KEY` | — | Free tier, serves Qwen. The easiest way out of mock mode. |
| `OPENROUTER_API_KEY` | — | Free `:free` models; also a good failover target |
| `<PROVIDER>_MODEL` | — | Override a model id when a vendor retires one |
| `DRIFT_WINDOW_SIZE` | `80` | Reference and detection window, in residuals |
| `DRIFT_COOLDOWN_TICKS` | `120` | Debounce, so one regime shift is one alert |
| `HAT_MIN_SAMPLES` | `40` | Labelled samples before predictions are emitted |
| `ALLOWED_LATENESS_S` | `900` | **Event-time** lateness budget, not wall clock |
| `SEC_USER_AGENT` | — | Required for EDGAR; `"Name email@example.com"` |

---

## 6. Verifying it is real

The system is built so that a broken pipeline is visibly broken:

```bash
make verify        # tests, bus contract suite, MCP import-boundary check
curl localhost:8000/health   | jq   # active adapter per port
curl localhost:8000/metrics         # Prometheus counters
```

- Unmeasured metrics are `null` and render as `—`. Zero is never used for
  "unknown", so a dead pipeline cannot look like a quiet one.
- `grep -rn "Math.random" web/` returns nothing.
- The banner appears whenever the LLM is mocked or has failed over, alerts have
  been dropped, or events were lost past the lateness budget.
- `docs/MOCKS.md` lists every synthetic path. In the demo the only one on the
  data path is `--inject-drift`, which is opt-in and logs a warning.
