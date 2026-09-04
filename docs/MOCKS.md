# Mocks, Stubs, and Synthetic Data

Every piece of fake, synthetic, or placeholder data currently in the system, and what it would take to make each real.

Per the build brief's ground rules, a stub is permitted only when it is (a) behind an explicit `MOCK_*` env flag, (b) logging a loud `WARNING: <component> running in mock mode` on startup, and (c) listed here — and mock mode must be off in `docker-compose.yml`.

**None of the items below currently satisfy any of those three conditions.** They are silent, unflagged, and on by default. That is the gap this file opens.

Baseline recorded 2026-08-28 at repo HEAD `22d0201`.

---

## M-1 · Fabricated bid/ask spread — **highest severity**

| | |
|---|---|
| **Location** | `producer-src/kafka-producer.py:57-60` |
| **Flag** | none — always on |
| **Warning logged** | none |
| **Consumed by** | `consumer-src/pipeline.py:24-27`, `consumer-src/process-stream.py:31-35` |

```python
spread_pct = random.uniform(0.0005, 0.0015)
spread = price * spread_pct
bid = round(price - spread/2, 2)
ask = round(price + spread/2, 2)
```

CoinGecko's simple-price endpoint returns a single price and no order-book data. The producer invents the spread with a random number generator, publishes `bid`/`ask` to Kafka as if they were observed market data, and the Pathway consumer then computes `spread` and `mid_price` from them and writes both to `market_data.csv` and `symbol_statistics.jsonl`.

The result is that the pipeline's only two derived quantities are functions of `random.uniform`. Any latency or throughput benchmark run over this stream is measuring real work, but every *financial* value it produces is noise.

**To make real:** take bid/ask from a source that publishes an order book (Polygon.io quotes, or an exchange L1 feed). If a price-only source must be used, drop `bid`/`ask` from the schema entirely rather than synthesising them — a missing field is honest, an invented one is not.

---

## M-2 · Synthetic document corpus behind every agent answer

| | |
|---|---|
| **Location** | `AgnoANDPathway/financial_documents/` (7 files) |
| **Flag** | none — this is the only corpus |
| **Warning logged** | none |
| **Consumed by** | `AgnoANDPathway/main.py:70-76` → DocumentStore → all six agents via MCP |

| File | Size | Nature |
|---|---|---|
| `AAPL_dummy_SEC_10K.txt` | 3.2 MB | Self-identified dummy; commission file number `000-00000`; fiscal year ended 2025-09-30 |
| `AAPL_Q4_2023_Earnings_Transcript.txt` | 11.8 KB | Curated sample transcript |
| `tech_sector_news_nov_2023.txt` | 11.4 KB | GenAI-authored (per report Appendix B) |
| `momentum_strategy_backtest_results.txt` | 14.0 KB | Curated backtest output — **not produced by any code in this repo** |
| `tech_sector_analysis.txt` | 1.8 KB | Curated |
| `healthcare_stocks_report.txt` | 2.2 KB | Curated |
| `sample_financial_report.txt` | 1.6 KB | Curated |

This is the substrate for claims C-25 and C-26. The retrieval machinery around it is genuine — real embeddings, real KNN, real streaming index — but everything it retrieves is invented. The MCP DocumentStore also never reads the **real** SEC filings that `filingsPipeline` writes to MongoDB; the two subsystems are wired to different data entirely.

Note `momentum_strategy_backtest_results.txt` in particular: the Quant agent cites backtest results that no code in this repository generated.

**To make real:** point the DocumentStore at the MongoDB filings and transcripts the EDGAR pipeline already produces (Phase 6), and keep the synthetic corpus only as a test fixture under `tests/fixtures/`.

---

## M-3 · Hardcoded ticker universe standing in for the Initial Selector

| | |
|---|---|
| **Location** | `filingsPipeline/sec_filings.py:51-58` |
| **Flag** | none |
| **Warning logged** | none |

```python
# Sample 50 US tickers
TICKERS = ['AAPL', 'MSFT', 'GOOGL', ...]   # 50 literals
```

This list is what the report's ">10,000 equities reduced to ~50" (C-02, §4.1) actually refers to. No filtering occurs; the number 50 is a property of the source code, not of any selection process.

**To make real:** Phase 2 — a selector reading a full-market listing, applying toggleable filters, and emitting a versioned `universes` document with `source_count`, per-filter attrition, and scores.

---

## M-4 · Orphaned news consumer with no producer

| | |
|---|---|
| **Location** | `initial_selection/news_consumer_src/news_consumer_updated.py:30` |
| **Flag** | none |
| **Warning logged** | none |

The consumer subscribes to the Kafka topic `news-stocks`. **Nothing in the repository publishes to that topic** — the only producer emits to `market-data`. The consumer is well-built (TTL indexes, upserts, concurrent writes, graceful shutdown) but will idle forever against an empty topic.

Consequently the news half of C-06 has no data path at all, and the news sentiment in C-37 has no source.

**To make real:** add a news producer (Phase 1) writing to `market.news`, or reconcile the topic name against whatever is actually published.

---

## M-5 · Unused dependency implying a service that does not exist

| | |
|---|---|
| **Location** | `AgnoANDPathway/requirements.txt:20` |

`fastapi>=0.104.0` is declared but never imported anywhere in the repository. Its presence in the dependency list is the only trace of the FastAPI alert-polling service the report describes in §4.3 and §5.3 (C-19).

**To make real:** Phase 5 — build the API service, or remove the dependency so the manifest stops implying a component that isn't there.

---

## Summary of required flags

Once Phase 1 begins, each surviving stub must be brought under the mock discipline:

| Item | Required env flag | Required startup warning |
|---|---|---|
| M-1 synthetic spread | `MOCK_MARKET_MICROSTRUCTURE` | `WARNING: bid/ask spread running in mock mode` |
| M-2 synthetic corpus | `MOCK_DOCUMENT_CORPUS` | `WARNING: document store running in mock mode` |
| M-3 hardcoded universe | `MOCK_UNIVERSE` | `WARNING: selector running in mock mode` |

M-4 and M-5 are not mocks to be flagged — they are dead code paths to be either completed or removed.

All three flags must default to off in `docker-compose.yml`.

---

## M-6 · Injected regime shift for the demo · **flagged and off by default**

| | |
|---|---|
| **Location** | `services/ingest/drift_injection.py`, via `--inject-drift` |
| **Flag** | CLI only — never on by default, never in a live profile |
| **Warning logged** | `WARNING drift-injection | INJECTING REGIME SHIFT: symbol=… at bar …` |

`make demo` has to show a drift alert. Real market data over a few days usually
contains no regime change sharp enough to trip a correctly-tuned detector, and
the wrong response would be to loosen the detector until it fires on noise —
that would be a fabricated result.

Instead the demo injects a genuine regime shift into one symbol and lets the
detector find it honestly. Measured effect on the shipped fixtures: AAPL
residual standard deviation rises from 0.002216 to 0.006973 (3.15×). At
`window_size=80` the detector raises exactly one alert, on AAPL, while MSFT and
NVDA — which are not injected — stay completely silent.

The shift is applied as a single positive multiplicative factor to all four
OHLC values of a bar, which preserves every OHLC invariant, so injected bars
remain valid market bars rather than impossible ones.

**This is the only thing in the demo path that modifies market data.** It is
requested explicitly on the command line, logs a `WARNING` naming the symbol and
the shift point, and prints the injection point in the replay summary. Without
`--inject-drift` the replay is unmodified real data.


---

## M-7 · `LLM_PROVIDER=offline` · **flagged, and no longer necessary**

| | |
|---|---|
| **Location** | `services/llm/router.py`, class `OfflineProvider` |
| **Flag** | `LLM_PROVIDER=offline` (the default) |
| **Warning logged** | `WARNING: LLM running in mock mode (LLM_PROVIDER=offline)…` |
| **Visible in UI** | Amber banner on every dashboard view; a note on the PDF |

The offline provider does not call a model. It extracts salient lines from the
retrieved context and returns them prefixed with `[offline mode — extractive
summary, no model was called]`. It exists so the pipeline is demoable with no
credentials at all, and it never claims to be a model.

Everything around it stays real: the numbers, charts, residuals, drift
statistics and cited `doc_id`s in an offline run are genuine pipeline output.
Only the connective prose is mechanical.

**This mock is now avoidable at zero cost.** Groq and OpenRouter both serve
Qwen models on a free tier:

```bash
# 1. free key from https://console.groq.com/keys
# 2. in .env:
GROQ_API_KEY=gsk_...
LLM_PROVIDER=groq
```

Any provider with a key joins the failover chain, cheapest first. That is worth
doing on a free tier specifically — rate limits are tight, and a second key
turns a 429 into a visible failover rather than a failed run.


---

## M-8 · CSV replay is now a *fallback*, not the only path

Historical replay from `data/replay/*.csv` is no longer the sole source of
ticks. `MARKET_SOURCE=yahoo_ws` streams **real live market data** with no API
key (see `docs/RUNBOOK.md` section 4c).

Replay is not a mock — the CSVs hold genuine historical OHLCV from Yahoo
Finance, and pacing them is a legitimate way to get a deterministic, repeatable
run for grading. But it is *historical*, and the system must never present it
as live:

* `MarketTick.source` is `replay` or `live` on every single event.
* `/health` reports `market_source` under `adapters`.
* When a live source cannot start, the fallback to replay logs a seven-line
  banner and the dashboard shows `REPLAY`. It is never silent.

The one genuinely synthetic thing on the data path remains `--inject-drift`
(M-6), which is opt-in and warns on use.
