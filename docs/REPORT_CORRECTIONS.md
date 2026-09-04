# Report Corrections

Findings where `PS_3_EndTerm_Report.pdf` states something the code does not support. Per the build brief's ground rules, **the report gets corrected, not the code** — measured reality is recorded here and the report text is amended to match.

Opened 2026-08-28 from the Phase 0 audit (`docs/CLAIMS_AUDIT.md`), against repo HEAD `22d0201`.

---

## Category A — Claims contradicted by the code as written

These are not gaps to be filled later; the report currently describes the code inaccurately, and the text is wrong today regardless of what gets built.

### A-1 · §8.5 — Arelle is not used for XBRL extraction

> **Report says:** "We deployed a robust normalization pipeline utilizing Arelle for XBRL extraction alongside custom text cleaning processors."

**Reality:** Arelle is not a dependency and is never imported. The string "Arelle" occurs exactly once in the repository, inside an ASCII-art banner at `filingsPipeline/wrapper.py:62`. XBRL and filing parsing are performed with `lxml`, `BeautifulSoup`, and `html2text` (`filingsPipeline/parser.py:5-6`, `filingsPipeline/requirements.txt`).

**Correction:** either adopt Arelle genuinely (Phase 6), or amend §8.5 to name the parsers actually used. Do not leave the sentence as-is.

---

### A-2 · §7.3 — There is no OpenAI → Gemini failover

> **Report says:** "the inference pipeline prevents single-point failures by automatically falling back from OpenAI to LiteLLM (Gemini) during outages."

**Reality:** OpenAI is never called anywhere in the system. All six agents are hardcoded to `Gemini(id="gemini-2.5-flash")` (`AgnoANDPathway/agents/*.py:25-28`). There is nothing to fail over *from*. LiteLLM does appear (`filingsPipeline/llm_extractor_final.py:15`) but as the *primary* caller in the unrelated Form-4 extractor, not as a fallback tier. No circuit breaker and no fallback counter exist.

**Correction:** implement the router (Phase 8, C-30) or amend §7.3 to state that Gemini is the sole provider and that failover is future work.

---

### A-3 · §7.1 / §3 — Data source is neither live equities nor Polygon.io

> **Report says (§7.1):** "we ingest live market ticks and real-time news via high-frequency WebSockets."
> **Report says (§3):** feasibility is "anchored in ... real-time APIs from Polygon.io."
> **Report says (Appendix B):** "Historical OHLCV price data is sourced from Yahoo Finance ... the Pathway demo library streams rows from the CSV files."

**Reality:** all three descriptions are wrong. `producer-src/kafka-producer.py` polls the **CoinGecko REST API every 10 seconds** for **BTC, ETH, and LTC**. There is no WebSocket, no Polygon.io, no Yahoo Finance, no `pathway.demo` replay, and no US equity. The `bid` and `ask` fields are **not market data at all** — they are synthesised from the mid price with `random.uniform(0.0005, 0.0015)` (`kafka-producer.py:57-60`), and the Pathway consumer then computes `spread` from these invented numbers (`consumer-src/pipeline.py:24-27`).

This is the most serious correction in the document: a derived quantity presented as market microstructure is manufactured by a random number generator.

**Correction:** build both `DATA_SOURCE=replay|live` paths (Phase 1) and rewrite §7.1, §3, and Appendix B to describe whichever is shipped. Until an equities source exists, the report must not claim US equities. Either way, the synthetic spread must be removed or explicitly labelled as simulated everywhere it surfaces.

---

### A-4 · §4.1 — The "~50 stocks" is a hardcoded list, not a selection

> **Report says:** "narrowing the universe of over 10,000 U.S. equities down to a high-quality, tractable subset of approximately 50 stocks per asset class ... driven by user-defined parameters."

**Reality:** no Initial Selector exists. The 50 symbols are a literal Python list at `filingsPipeline/sec_filings.py:51-58`, commented `# Sample 50 US tickers`. No filter, score, or funnel runs; the ">10,000" figure has no source in the code; `initial_selection/` contains only a Kafka→Mongo news consumer.

**Correction:** implement the selector (Phase 2) so the count is an *output*, then report the real `source_count` and per-filter attrition. Also drop "per asset class" — §11 concedes the system is single-asset-class.

---

### A-5 · §4.4 — Agents do not access data exclusively through MCP

> **Report says:** "These agents interact exclusively through Model Context Protocol (MCP) tools."

**Reality:** the Quant Insights agent is additionally given `PythonTools()` — an arbitrary-code-execution tool — at `AgnoANDPathway/agents/quant_insights_agent.py:36-43`. No import boundary is enforced. "Exclusively" is false as written.

**Correction:** remove the back door and add the CI import check (Phase 7), or strike "exclusively".

---

### A-6 · §10.4 — Describes debugging of a component that does not exist

> **Report says:** "Concurrency management was significantly streamlined by implementing a global alert queue. Centralizing alert handling through a thread-safe, locked deque eliminated the race conditions that initially plagued our multi-agent setup."

**Reality:** there is no alert queue, no `deque`, and no lock anywhere in the repository. This passage narrates an operational history — problems encountered, a fix applied, races eliminated — for code that was never written.

**Correction:** remove the passage, or make it true (Phase 5, C-18) and rewrite it to describe what the implementation actually does.

---

### A-7 · §5.4 — Appwrite is entirely absent, and "exclusively" contradicts the same paragraph

> **Report says:** "For the reasoning and interaction layer, we rely exclusively on Appwrite caching mechanisms to store session memory and intermediate reasoning steps."

**Reality:** zero occurrences of "appwrite" in the repository. Session state lives only in the Agno team's in-process memory and is lost when the CLI exits. The word "exclusively" also sits awkwardly beside the same section's description of MongoDB.

**Correction:** implement Appwrite (Phase 9) or amend §5.4 to state the real storage split, and drop "exclusively" in either case.

---

## Category B — Metrics stated without measurement

Every number in §6 is currently unsupported: there is no `benchmarks/` directory, no measurement harness, and no results file. Most of these numbers describe components that do not exist, so they cannot be re-derived — they must be *produced* by Phase 11 scripts and then written back here.

| Report claim | § | Stated value | Measured value | Status |
|---|---|---|---|---|
| Pathway update latency | 6.1 | 7–12 ms | *not yet measured* | Pending `benchmarks/latency.py` |
| HAT prediction latency | 6.1 | 3–5 ms | *n/a — no HAT exists* | Blocked on Phase 4 |
| Drift detection latency | 6.1 | 5–8 ms (300-tick window) | *n/a — no detector exists* | Blocked on Phase 5 |
| Agent response latency | 6.1 | 1.5–2.0 s | *not yet measured* | Pending `benchmarks/latency.py` |
| Directional accuracy | 6.2 | 58–63% | *n/a — no model exists* | Blocked on Phase 4 |
| Drift sensitivity | 6.2 | 0.85 | *n/a — no detector exists* | Blocked on Phase 5 |
| Drift false-positive rate | 6.2 | 0.12 | *n/a — no detector exists* | Blocked on Phase 5 |
| ROUGE-L | 6.3 | 0.65 | *not yet measured* | Pending `benchmarks/summary_eval.py` |
| METEOR | 6.3 | 0.75 | *not yet measured* | Pending `benchmarks/summary_eval.py` |
| Semantic similarity | 6.3 | 0.90 | *not yet measured* | Pending `benchmarks/summary_eval.py` |

**Three definitional problems must be fixed in the report text regardless of what the benchmarks return:**

- **§6.1 gives ranges, not percentiles.** "7–12 ms" says nothing about the tail. Replace with p50/p95/p99.
- **§6.2 gives accuracy with no baseline.** 58–63% directional accuracy is uninterpretable without a majority-class and random baseline alongside it, and without stating that evaluation is prequential (test-then-train).
- **§6.3 gives scores with no reference set.** A semantic similarity of 0.90 against an undisclosed corpus is not a result. The reference set's size and provenance must be stated and the set committed.

**Rule for this file going forward:** when a benchmark returns a value outside the report's stated range, record the measured value in the table above and amend the report. Do not tune the benchmark to hit the published number.

---

## Category C — Structural mismatches

### C-1 · §5.1 vs §7.1 vs Appendix B — three different ingestion backbones

§5.1 says Confluent, §7.1 says Apache Kafka, Appendix B says a local broker. The code runs `confluentinc/cp-kafka` images in a self-hosted 3-broker cluster — Apache Kafka via Confluent's distribution, which is **not** Confluent Cloud. Pick one description and use it in all three places. Recommended: "self-hosted Apache Kafka."

### C-2 · §4.4 — agent roster does not match the code

The report names five specialists: Quant, Fundamental, Earnings, **Research**, and **Market Risk**. The code has six agents: `market_analyst`, `fundamental_analyst`, `earnings_analyst`, `risk_macro_analyst`, `quant_insights_agent`, and `pdf_generator_agent`. There is no Research agent; Market and Risk are two agents, not one; and the PDF generator is unmentioned in the report.

### C-3 · Figure 1 — architecture diagrams do not match any module

The two architecture visuals in §5 depict subsystems (drift engine, alert queue, FastAPI layer, frontend) that have no counterpart in `services/` or anywhere else. Per the brief's definition of done, both figures must be regenerated from real module names once the build lands.

### C-4 · §11 lists as future work the only asset class actually implemented

§11 proposes expanding "beyond U.S. equities to include ... crypto." Crypto is the *only* asset class the running code supports; US equities are the ones absent. As written, the future-work section inverts the system's actual state.
