# Claims Audit — PS_3_EndTerm_Report.pdf vs. repository

**Audited:** 2026-08-28 · **Repo HEAD:** `22d0201` · **Report:** `PS_3_EndTerm_Report.pdf` (8 pages, Inter IIT Tech Meet 14.0 – Pathway, Team-18)

Status vocabulary: `IMPLEMENTED` (code exists, runs, tested) · `PARTIAL` (code exists, incomplete or untested) · `MISSING` (no code) · `MOCKED` (fake data behind it) · `CONFLICT` (report contradicts itself or the code).

## Scoreboard

| Status | Count | Claim IDs |
|---|---|---|
| `IMPLEMENTED` | 4 | C-21, C-24, C-27, C-29 |
| `PARTIAL` | 13 | C-01, C-05, C-22, C-25, C-26, C-31, C-33, C-34, C-35, C-38, C-40, C-42, C-44 |
| `MISSING` | 29 | C-03, C-04, C-07, C-08, C-09, C-10, C-11, C-12, C-13, C-14, C-15, C-16, C-17, C-18, C-19, C-20, C-30, C-32, C-36, C-37, C-39, C-41, C-43, C-45, C-46, C-47, C-48, C-49, C-50 |
| `MOCKED` | 2 | C-02, C-23 |
| `CONFLICT` | 2 | C-06, C-28 |

**Headline:** the report's central thesis is a residual-driven drift-detection pipeline (§1, §2.2, §2.3, §4.3, §5.3, Table 1). **None of it exists.** There is no online model, no residual stream, no drift detector, no alert queue, and no FastAPI service. Verified by exhaustive search across all `.py`, `.yml`, `.sh`, `.txt`:

```
HoeffdingAdaptiveTree: 0   residual: 0        SlidingWindowDetector: 0
river (as import):     0   kl_divergence: 0   ks_2samp: 0
drift:                 0   deque: 0           watermark: 0
tumbling:              0   sliding: 0         windowby: 0
RSI/MACD/bollinger/heikin (as code): 0
prometheus: 0              appwrite: 0        polygon: 0
```

`RSI` and `river` return grep hits only as substrings of "ve**rsi**on" / "pa**rsi**ng" and "d**river**s". `fastapi` appears once, as an unused line in a requirements file. `arelle` appears once, inside an ASCII-art banner.

What *is* real and good: the Pathway MCP DocumentStore server, the Agno team orchestration, and the SEC EDGAR ingestion pipeline. Those three are genuine engineering and are the foundation the rest should be built on.

## Audit table

| ID | Claim in report | § | Status | Evidence path | Gap |
|---|---|---|---|---|---|
| C-01 | Streaming-native architecture on Pathway; no batch recompute | 2.1, 4.2 | `PARTIAL` | `consumer-src/pipeline.py:12-46`, `AgnoANDPathway/main.py:70-110` | Pathway is genuinely used, but the entire stream transform is `spread`, `mid_price`, and a `groupby.reduce` of count/avg/min/max. None of the claimed incremental analytics exist. |
| C-02 | Initial Selector reduces >10,000 US equities to ~50 per asset class | 4.1 | `MOCKED` | `filingsPipeline/sec_filings.py:51-58` | No selector subsystem exists. The "~50" is a **hardcoded Python list of 50 tickers**. `initial_selection/` contains only a news consumer — no selection logic at all. There is no source of the ">10,000" figure. |
| C-03 | Selector uses sector, market cap, volatility, liquidity + OHLCV risk metrics | 4.1 | `MISSING` | — | No filter, score, or funnel code anywhere. |
| C-04 | Two-level signal strategy: long-term trend defines universe, short-term executes inside it | 2.4 | `MISSING` | — | Neither level exists; no trend score, no intraday signal. |
| C-05 | Confluent/Kafka backbone; partitioning, replication, at-least-once, replay | 5.1, 7.1 | `PARTIAL` | `docker-compose.yml:16-107` | Real 3-broker cluster, `RF=3`, `MIN_INSYNC_REPLICAS=2` — genuinely durable. But `AUTO_CREATE_TOPICS_ENABLE: true` with no explicit partition count, no retention config, no idempotency key, and replay is never exercised or tested. Uses ZooKeeper, not KRaft. |
| C-06 | Live market ticks + news over WebSockets | 7.1 | `CONFLICT` | `producer-src/kafka-producer.py:11-30,74` | Producer is a **CoinGecko REST poll every 10 s** for **BTC/ETH/LTC** — crypto, not US equities; polling, not WebSockets; 0.1 Hz, not high-frequency. `bid`/`ask` are **fabricated with `random.uniform`**. No news producer exists at all: the `news-stocks` consumer has no publisher. |
| C-07 | Pathway watermarks handle out-of-order and late arrivals | 5.1 | `MISSING` | — | No watermark or allowed-lateness configuration; no late-arrival counter. |
| C-08 | Tumbling *and* sliding windows for time alignment | 5.1, 7.2 | `MISSING` | — | Zero `windowby` calls. The only aggregation is an unwindowed global `groupby`. |
| C-09 | Incremental RSI, MACD, Bollinger Bands, Heikin Ashi in constant time | 5.2 | `MISSING` | — | No indicator code in any form, incremental or batch. |
| C-10 | On-the-fly volatility features | 5.2 | `MISSING` | — | No volatility computation. |
| C-11 | CSV Tail Reader feeds the online model | 5.3 | `MISSING` | — | No tail reader; no online model to feed. |
| C-12 | Hoeffding Adaptive Tree updates per tick via online learning loop | 2.2, 5.3 | `MISSING` | — | `river` is not a dependency in any `requirements.txt`. No HAT. |
| C-13 | Residual = actual − HAT prediction, computed in real time, stored incrementally | 5.3, Table 1 | `MISSING` | — | The report's central mechanism. Zero occurrences of "residual" in the codebase. |
| C-14 | `SlidingWindowDetector` buffers recent residuals (300-tick window) | 5.3, 6.1 | `MISSING` | — | Named class does not exist. |
| C-15 | KL divergence detects magnitude of distributional shift | 2.3, 5.3 | `MISSING` | — | No KL implementation. |
| C-16 | KS test detects shape/quantile change | 2.3, 5.3 | `MISSING` | — | No `scipy.stats.ks_2samp`; `scipy` is not a dependency. |
| C-17 | Drift trigger fires on threshold breach and escalates to interpretability layer | 2.3, Table 1 | `MISSING` | — | No trigger, no threshold, no escalation path. |
| C-18 | Global Alert Queue = thread-safe deque with locking | 5.3, 10.4 | `MISSING` | — | §10.4 additionally claims this design "eliminated the race conditions that initially plagued our multi-agent setup" — narrating the debugging history of a component that has no implementation. |
| C-19 | FastAPI polls the queue and triggers agentic workflows | 4.3, 5.3 | `MISSING` | `AgnoANDPathway/requirements.txt:20` | `fastapi>=0.104.0` is declared as a dependency but **never imported**. No API service, no routes, no server process. |
| C-20 | LLM-driven news justification for drift events | 1, 12 | `MISSING` | — | No drift events to justify. Agents can semantically search a GenAI-authored news file, but nothing links news to an anomaly. |
| C-21 | Agno-based Team-Leader orchestrator | 4.4, 5.5 | `IMPLEMENTED` | `AgnoANDPathway/multi_agent_orchestrator.py:74-131` | Real `agno.team.Team` with a Team-Lead model, member list, and orchestration instructions. |
| C-22 | Five specialist agents: Quant, Fundamental, Earnings, Research, Market Risk | 4.4, 5.5 | `PARTIAL` | `AgnoANDPathway/agents/` | Six agents exist and the roster does not match: the report names a **Research** agent (absent) and a single **Market Risk** agent; the repo has *separate* `market_analyst` and `risk_macro_analyst`, plus an undocumented `pdf_generator_agent`. |
| C-23 | Agents access data *exclusively* through MCP tools | 4.4 | `MOCKED` | `AgnoANDPathway/agents/quant_insights_agent.py:36-43` | Falsified by the code: the Quant agent is handed `PythonTools()` — **arbitrary code execution** — alongside its MCP tools. "Exclusively" is not true, and no import boundary is enforced anywhere. |
| C-24 | MCP Server exposes Pathway Document Store; MCP Client in orchestrator | 5.5 | `IMPLEMENTED` | `AgnoANDPathway/main.py:100-131`, `tools/pathway_mcp_tools.py:27-40` | Genuine `PathwayMcp` server over a `DocumentStore` (Gemini embedder, KNN index, streaming `fs.read`), consumed by a shared `fastmcp` client with a concurrency semaphore. The strongest component in the repo. |
| C-25 | Retrieval of filings, transcripts, normalized XBRL, time-series features, alert summaries | 4.4 | `PARTIAL` | `AgnoANDPathway/tools/pathway_mcp_tools.py:72-151` | Only **three generic tools** exist: `statistics_query`, `inputs_query`, `retrieve_query`. No XBRL tool, no features tool, no alerts tool. Retrieval runs over 7 local `.txt` files and **never touches** the MongoDB filings that `filingsPipeline` produces — the two subsystems are never connected. |
| C-26 | Decisions grounded in retrieved context, not parametric knowledge | 4.4 | `PARTIAL` | `AgnoANDPathway/agents/*.py` | Prompts do instruct retrieval, but nothing enforces or verifies grounding, no `doc_id` is returned that could be cited, and the corpus itself is synthetic (see `docs/MOCKS.md`). |
| C-27 | SEC EDGAR ingestion with compliant user-agent + throttling | 7.3 | `IMPLEMENTED` | `filingsPipeline/sec_filings.py:39,100,106-109` | `User-Agent: "{name} {email}"` sourced from env and hard-failing if unset; `REQUEST_DELAY = 0.1 s` = 10 req/s, matching SEC policy. Correctly done. |
| C-28 | XBRL normalization via Arelle + custom text cleaners | 8.5 | `CONFLICT` | `filingsPipeline/wrapper.py:62`, `filingsPipeline/parser.py:5-6`, `filingsPipeline/requirements.txt` | **Arelle is never used.** It appears exactly once, inside an ASCII-art banner string reading "Powered by SEC EDGAR API + Arelle Parser". It is not a dependency. Actual parsing is `lxml` + `BeautifulSoup` + `html2text`. The claim is contradicted by the code it describes. |
| C-29 | Exponential backoff on upstream rate limits/outages | 7.3 | `IMPLEMENTED` | `filingsPipeline/sec_filings.py:73-90` | Real `exponential_backoff` decorator, `max_retries=5`, applied to the fetch path. No jitter, but the claim holds as stated. |
| C-30 | OpenAI → LiteLLM (Gemini) automatic failover | 7.3 | `MISSING` | `AgnoANDPathway/agents/*.py:25-28`, `filingsPipeline/llm_extractor_final.py:15` | Every agent is hardcoded to `Gemini(id="gemini-2.5-flash")`. **OpenAI is never used**, so there is nothing to fail over *from*. LiteLLM appears only in the unrelated Form-4 extractor, where it is the primary caller, not a fallback. No circuit breaker, no counter. |
| C-31 | MongoDB as structured data lake (filings, transcripts, selector output) | 5.4 | `PARTIAL` | `filingsPipeline/sec_filings.py:493-529` | Filings/facts/contexts/units collections with proper compound indexes — solid work. But **selector output is absent** (no selector) and transcripts are never written to Mongo. |
| C-32 | Appwrite caching for session memory + intermediate reasoning steps | 5.4, 4.5 | `MISSING` | — | Zero occurrences of "appwrite" in the repository. §5.4's "we rely exclusively on Appwrite caching mechanisms" has no implementation whatsoever. |
| C-33 | Intent Classifier separates follow-up queries from substantive critiques | 5.5 | `PARTIAL` | `AgnoANDPathway/multi_agent_orchestrator.py:48-70` | Genuinely exists — an LLM classifier over `CRITIQUE`/`QUERY`/`EXIT`. But there is no labelled eval set and no measured accuracy, so its behaviour is asserted rather than known. Silently defaults to `QUERY` on any exception. |
| C-34 | Repair Prompt Generator reinjects refinement instruction, regenerates PDF | 5.5 | `PARTIAL` | `AgnoANDPathway/multi_agent_orchestrator.py:181-192` | A fixed f-string prompt template, not a generator: it does not target the offending section and regenerates the **whole** report. No `report_version` chain, so the "iterative, deterministic feedback loop" is not inspectable. |
| C-35 | PDF investment report generator (narrative, charts, allocations, risk) | 4.5, 9 | `PARTIAL` | `AgnoANDPathway/tools/pdf_tools.py:10-16`, `tools/visualization_tools.py` | Real ReportLab generator with chart tools. Narrative and charts are supported; **allocations summing to 1, a risk summary, drift events, and a sources appendix are not**. Charts are drawn from whatever the LLM passes in, not from a feature store. |
| C-36 | Live-updating leaderboard driven by Pathway streaming updates | 9 | `MISSING` | — | No frontend exists: no `package.json`, no `.tsx`/`.jsx`, no `web/`. |
| C-37 | Interactive per-asset cards: indicators, KPI fundamentals, news sentiment | 9 | `MISSING` | — | No frontend — and none of the three data sources exist to populate it. |
| C-38 | AI Analyst Chat backed by session memory | 9 | `PARTIAL` | `AgnoANDPathway/multi_agent_orchestrator.py:134-200` | A **terminal `input()` loop**, not a chat UI. Context persists only in the Agno team's in-process state — lost on exit. Not a session store. |
| C-39 | Appwrite auth, sessions, device trust, role-based access | 9, C | `MISSING` | — | No authentication of any kind anywhere in the system. |
| C-40 | Live indexing of portfolio weights, rolling risk scores, alerts, residual streams | 7.4 | `PARTIAL` | `AgnoANDPathway/main.py:70-76` | Document indexing **is** genuinely live (`mode="streaming"` over the docs directory). But of the four things §7.4 actually names — portfolio weights, rolling risk scores, alerts, residuals — **none exist**. |
| C-41 | Prometheus metrics: throughput, latency, drift frequency, agent tool usage, LLM latency | 4.6, 5.6 | `MISSING` | — | **No Prometheus** in any of the three compose files. Not a dependency. Zero metrics are emitted by any service. |
| C-42 | Promtail → Loki logging with agent decision traces | 5.6 | `PARTIAL` | `filingsPipeline/docker-compose.yml:56-80`, `filingsPipeline/logging_config.py` | Loki + Promtail containers and `structlog` JSON logging are real — but **only for the filings pipeline**. The agents run in a different stack with no Promtail, so "agent decision traces" are shipped nowhere. No `trace_id` propagation. |
| C-43 | Grafana dashboards correlating system metrics with financial signals | 5.6 | `MISSING` | `filingsPipeline/grafana/provisioning/datasources/datasource.yml` | Grafana is provisioned with a **Loki datasource only** and **zero dashboards**. With no Prometheus there are no system metrics to correlate, and no drift events to correlate them against. |
| C-44 | Full Docker containerization, one container per subsystem | C | `PARTIAL` | `docker-compose.yml`, `filingsPipeline/docker-compose.yml`, `AgnoANDPathway/docker-compose.yml` | Three **mutually disconnected** stacks on separate networks — the README itself concedes they do not interconnect. Containers for the alerting service, API, and frontend are absent because those subsystems are absent. |
| C-45 | Next.js frontend + Axios against FastAPI | C | `MISSING` | — | Neither half exists: no Next.js, no Axios, and no FastAPI server to call. |
| C-46 | Latency: Pathway 7–12 ms, HAT 3–5 ms, drift 5–8 ms, agents 1.5–2.0 s | 6.1 | `MISSING` | — | No `benchmarks/`, no measurement harness, no results. Three of the four rows time components that do not exist. **Unsubstantiated.** |
| C-47 | Directional accuracy 58–63%, drift sensitivity 0.85, false positives 0.12 | 6.2 | `MISSING` | — | No model, no labels, no evaluation, no baseline. **Unsubstantiated.** |
| C-48 | ROUGE-L 0.65, METEOR 0.75, semantic similarity 0.90 | 6.3 | `MISSING` | — | No eval harness and no reference set; `rouge`/`nltk` are not dependencies. **Unsubstantiated.** |
| C-49 | Selective parallelism + strict context windows + deterministic agent fallbacks | 8.3 | `MISSING` | `AgnoANDPathway/multi_agent_orchestrator.py:108` | The orchestrator instruction states the opposite: *"Delegate tasks **sequentially** to Analysts."* No token budget is set on any agent; no fallback path — the exception handler prints a traceback and drops the run. |
| C-50 | Cached intermediate reasoning reduces redundant LLM calls | 8.4 | `MISSING` | — | No cache layer, no cache key, no hit/miss counters. |

## Conflicts to resolve before writing code

Each needs a decision, and the report needs an edit either way. Tracked in `docs/REPORT_CORRECTIONS.md`.

1. **Confluent vs. Kafka vs. local broker.** §5.1 says "Confluent as the enterprise-grade ingestion backbone"; §7.1 says "Apache Kafka"; Appendix B says a local Kafka broker. The code runs `confluentinc/cp-kafka` images — self-hosted Apache Kafka using Confluent's *distribution*, which is **not** Confluent Cloud. **Recommendation:** keep self-hosted Kafka in compose (migrate to KRaft, drop ZooKeeper), and make §5.1 say "Apache Kafka" consistently.

2. **Live feeds vs. CSV replay — and crypto vs. equities.** The sharpest contradiction in the report. §7.1 claims live WebSocket ticks and §3 cites Polygon.io; Appendix B says Yahoo Finance CSVs replayed by `pathway.demo`. The code does **neither**: it polls CoinGecko for three cryptocurrencies over REST every 10 seconds and fabricates the bid/ask spread with `random.uniform`. Meanwhile §11 lists crypto as *future* work — the system's only real asset class is the one the report defers. **Recommendation:** build both paths behind `DATA_SOURCE=replay|live`, default to `replay` for reproducible grading, and correct §3 and §7.1.

3. **"Exclusively Appwrite caching" (§5.4)** contradicts the same paragraph's use of MongoDB, and Appwrite is entirely absent from the code. **Recommendation:** state the real split — MongoDB = durable artifacts, Appwrite = auth + session state, Redis (if added) = hot cache — and drop "exclusively".

4. **News source.** Appendix B concedes news summaries are "curated using GenAI" — synthetic. The C-20 justification path would therefore explain real market moves using invented news. **Recommendation:** wire a real news API, or state the limitation explicitly and stop implying live news analysis in §1 and §12.

5. **"~50 stocks per asset class"** (§4.1) while §11 admits the system is US-equities-only and the code is in fact crypto-only. **Recommendation:** drop "per asset class"; make the count a parameter-driven output rather than a hardcoded list.

6. **Five agents vs. six** *(found during this audit, not in the original brief)*. §4.4 names Quant, Fundamental, Earnings, Research, and Risk. The code has no Research agent, splits Market and Risk into two, and adds an unmentioned PDF generator agent. **Recommendation:** reconcile the roster in code and report.

7. **Arelle** *(found during this audit)*. §8.5 names Arelle as the XBRL extraction engine; it exists only in a banner string. **Recommendation:** either adopt Arelle for real, or correct §8.5 to name `lxml`/BeautifulSoup.

8. **§10.4 narrates debugging that never happened** *(found during this audit)*. "Centralizing alert handling through a thread-safe, locked deque eliminated the race conditions that initially plagued our multi-agent setup" describes the operational history of a component with no implementation. Must be removed or made true.

## Recommended build order

Phases 1–5 of the build brief are the spine, and the audit confirms why: C-13 (residuals) is the hinge the report turns on, and it depends on C-09/C-12, which depend on C-05/C-07/C-08. Nothing in the agentic or dashboard layers is meaningful until that chain runs.

One deviation from the brief's ordering is worth flagging: **Phase 2 (Initial Selector) currently has no data source that matches it.** The selector operates on US equities; the only live producer emits crypto. Phase 1 must therefore settle conflict #2 and land an equities replay path before Phase 2 can produce a real funnel rather than another hardcoded list.

---

## Progress log

Appended as phases land. Status changes here are authoritative over the table above.

### Phase 1 (in progress) — commit `23292c9`

| ID | Was | Now | What changed |
|---|---|---|---|
| C-06 | `CONFLICT` | `PARTIAL` | The replay half is now real: `services/ingest/fetch_history.py` pulls genuine US-equities OHLCV, and 1,047 real bars (AAPL/MSFT/NVDA, 5m, 5d) are committed at `data/replay/`. The fabricated `random.uniform` spread is gone — `MarketTick.bid`/`ask` are optional and absent when the source has no order book. The **live WebSocket half remains missing**, so the claim stays `PARTIAL`. |
| C-07 | `MISSING` | `PARTIAL` | The producer can now generate deterministic out-of-order and late arrivals (`services/ingest/pacer.py`), which is the precondition for testing the claim. **The Pathway watermark layer that must survive them is still missing.** |

Also landed, not tied to a single claim: `packages/schemas/` establishes the provenance envelope (`event_id`, `event_ts`, `ingest_ts`, `process_ts`) that makes the section 6.1 latency claims measurable rather than asserted, and the deterministic `event_id` that makes replay idempotent (needed by C-05).

**Three defects found and fixed while testing against real multi-symbol data** — all three were cases of a flag or rate reporting something the stream did not contain:

1. Out-of-order lookahead compared against `ordered[i+1]`, which on interleaved symbols is the same timestamp for a different symbol — a zero gap and a no-op injection. Multi-symbol replays silently under-delivered the requested disorder rate.
2. The `out_of_order` flag was set from *intent*. With 5-second event spacing against a 5-second lateness budget, the delay is clamped below what overtaking requires, so events were flagged as disordered while arriving in perfect order. The flag is now derived from finished arrival order, and the shortfall is reported rather than hidden.
3. Injected intent and observed disorder are now distinct fields. A late event genuinely *is* also out of order, so the original mutual-exclusivity assertion was wrong on the observed flag; it holds on intent instead.

**Verification:** 38 tests pass, including Hypothesis property tests. Run with `.venv/Scripts/python.exe -m pytest tests/ -q`.

### Environment limitation affecting acceptance

Phase 1's stated acceptance (`make up`, `curl localhost:8000/health/pipeline`, kill-broker-and-replay) **cannot be executed in the current environment**: there is no Docker installed, WSL has no distribution installed, and Pathway does not run natively on Windows. Anything requiring Kafka, Pathway, or a container can be written here but not verified here.

The ingestion work above was deliberately structured around this — `pacer.py` and `csv_source.py` are pure, with no broker, container, or clock dependency, so the logic that actually carries claim C-07 is fully testable regardless. The same is true of the substance of several later phases: Phase 3's incremental indicators, Phase 4's `river` HAT wrapper, and Phase 5's KL/KS drift math are all pure Python and fully verifiable in this environment. Only the transport and orchestration layers are blocked.

### Phase 3 (complete) — incremental feature engine

| ID | Was | Now | What changed |
|---|---|---|---|
| C-09 | `MISSING` | `IMPLEMENTED` | RSI (Wilder), MACD, Bollinger Bands, and Heikin Ashi are implemented as stateful incremental operators in `services/pipeline/indicators/`. Each is O(1) per tick with bounded state. Correctness is established by parity against `ta` and from-scratch batch references; constant time is established by measurement, not assertion. |
| C-10 | `MISSING` | `IMPLEMENTED` | Five volatility estimators in `services/pipeline/indicators/vol.py`: rolling realised vol, EWMA (RiskMetrics), ATR (Wilder), Parkinson, and Garman–Klass. The two range-based estimators exist because the pipeline already carries OHLC — estimating volatility from closes alone discards most of the information in each bar. |
| C-01 | `PARTIAL` | `PARTIAL` | The "no batch recompute" half is now proven for the feature layer (flat cost across a 100× depth increase). The claim stays `PARTIAL` because these operators are not yet wired into a Pathway table — that is Phase 1's remaining work. |

**Evidence.** 98 tests pass; 91% coverage on `services/pipeline/` and `packages/schemas/`. Measured figures are in `docs/METRICS.md` and the raw run is at `benchmarks/results/20260828T165450Z-indicators.json`.

Per-tick p50 at 100,000 bars of history: RSI 1.50 µs, MACD 2.30 µs, Bollinger 3.10 µs, Heikin Ashi 2.10 µs, Volatility 4.90 µs — 13.90 µs for the full stack, flat within 1.02× across a 100× depth increase.

**The flatness check is verified capable of failing.** `tests/indicators/test_complexity.py` carries a deliberately O(n) rescanning RSI as a negative control, plus a bounded-state check with its own control. Both controls are detected. A flatness assertion that cannot fail would establish nothing, which is the same defect this audit found elsewhere in the project.

**Scope note on C-46.** The measured 13.90 µs is *not* a measurement of the report's "Pathway updates 7–12 ms". That figure covers an end-to-end engine update; this one covers indicator arithmetic called in-process. They are not comparable, and the gap is a difference in what is timed rather than evidence against the report. C-46 remains `MISSING`.

**Two definitional differences found and documented** rather than smoothed over with loose tolerances — in both cases a batch library and a streaming operator legitimately disagree during warm-up:

- RSI: Wilder's SMA seeding vs. `ta`'s pure-EMA seeding. This implementation follows Wilder; convergence against `ta` is asserted after 500 bars.
- MACD signal: `ta` masks the first 25 MACD values to NaN and seeds its signal EMA at bar 25; a streaming operator cannot retroactively mask what it has emitted. Convergence measured at 1.8e-3 (35 bars) → 5.9e-14 (150 bars).

### Phase 4 (partial) — online ML and residuals

| ID | Was | Now | What changed |
|---|---|---|---|
| C-12 | `MISSING` | `IMPLEMENTED` | `services/ml/hat.py` wraps `river.tree.HoeffdingAdaptiveTreeRegressor` in a per-symbol online loop. Target and feature vector are documented; `n_samples_seen`, `tree_nodes`, and `tree_height` are exported as gauges for Phase 10. |
| C-13 | `MISSING` | `IMPLEMENTED` | Residual = actual − predicted on the next-`h`-tick log return, emitted as a typed `Residual` record carrying both `predicted_at` and `label_ts`. |
| C-11 | `MISSING` | `MISSING` | The CSV tail reader is not built. The model is currently fed directly; the tail-follower with inode awareness and byte-offset resume remains outstanding. |

**The learn-after-predict discipline is the substantive part.** The wrapper predicts at tick `t`, parks the (features, prediction) pair, and learns only once tick `t+h` arrives and the label is genuinely knowable. Any path that learns on the same tick it predicts is look-ahead leakage, and it fails *silently* — the model still runs, still emits residuals, and simply reports an accuracy it could never achieve live. That would make report §6.2's 58–63% figure meaningless.

The guard is enforced in the `Residual` type itself, so it cannot be bypassed by a caller, and `tests/ml/test_hat.py` asserts that every residual's `label_ts` is strictly later than its `predicted_at`. `horizon=0` is rejected for the same reason. Out-of-order arrivals are refused settlement rather than allowed to corrupt the model.

Two further defaults chosen to avoid fabricated signal: predictions are `None` until `min_samples` labelled examples have been learned (river returns `0.0` from an untrained tree, and a stream of zeros is indistinguishable from a genuine "no move" forecast, which would produce residuals equal to the actual return and look exactly like sustained drift); and the target is the log **return**, not the price level, because a tree predicting price on a trending series scores well while learning nothing about direction.

**Evidence.** 23 tests pass, including a test that the model measurably improves on a learnable signal — without it, every other test would also pass for a model that predicts a constant forever.

`benchmarks/residual_adaptation.py` runs a 6,000-tick series whose return-generating rule inverts at tick 3,000: residual variance spikes 9.39×, then excess variance over the noise floor recovers 232.80×. Full table in `docs/METRICS.md`; plot at `benchmarks/results/20260828T170157Z-residual-adaptation.png`. The labelled shift point makes this a usable ground-truth fixture for the Phase 5 detector, which needs one to report detection delay and false-positive rate.

**A measurement trap found and recorded.** The first version of that benchmark judged adaptation by whether raw residual variance returned to its pre-shift level, and reported "no adaptation" at 1.18×. The verdict was wrong: the injected shift raises noise volatility 2.5×, so the noise floor rises 6.25× and raw variance *cannot* return to baseline however well the model adapts — the recovered variance was already within 0.2% of the new floor. Measuring excess over the regime's own noise floor removes the confound. Any metric anchored to pre-change absolute error will understate adaptation when the noise level changes too.
