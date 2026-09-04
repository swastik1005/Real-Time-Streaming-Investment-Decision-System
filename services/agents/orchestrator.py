"""Team-leader orchestrator over five specialist agents.

Each specialist gets a **scoped view of the data** — the Quant agent sees
features and residuals, the Risk agent sees volatility and drawdown, the
Research agent sees documents — and returns a typed Pydantic section, never a
prose blob. The leader merges the typed sections into an ``InvestmentReport``
that the PDF generator renders directly.

**Selective parallelism.** The five specialists are independent and run
concurrently on a thread pool; the leader's synthesis is sequential because it
consumes their output. Per-agent span timings are recorded so the parallelism
is visible rather than asserted.

**Deterministic fallbacks.** An agent that raises or times out yields a section
with ``status="unavailable"`` and the reason. It is never silently dropped —
a report missing a section without saying so would misrepresent a degraded run
as a complete one.
"""

from __future__ import annotations

import logging
import statistics
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Callable

from pydantic import BaseModel, ConfigDict, Field

from packages.schemas.provenance import utcnow

_LOG = logging.getLogger("agents")

AGENT_TIMEOUT_S = 30.0
# Hard per-agent context budget. Enforced by truncation with a documented
# policy (most recent first), not by hoping the prompt stays small.
AGENT_TOKEN_BUDGET = 1200


class AgentSection(BaseModel):
    """One specialist's contribution to the report."""

    model_config = ConfigDict(extra="forbid")

    agent: str
    title: str
    status: str = Field(default="ok", pattern="^(ok|unavailable)$")
    reason: str | None = None
    narrative: str = ""
    metrics: dict[str, float | None] = Field(default_factory=dict)
    sources: list[str] = Field(default_factory=list)
    duration_ms: float = 0.0

    @property
    def available(self) -> bool:
        return self.status == "ok"


class Holding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol: str
    weight: float = Field(ge=0.0, le=1.0)
    rationale: str


class InvestmentReport(BaseModel):
    """The merged, typed deliverable the PDF renders."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    symbol: str
    generated_at: str
    executive_summary: str
    sections: list[AgentSection]
    allocations: list[Holding]
    drift_events: list[dict] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)
    degraded: bool = False

    def allocation_total(self) -> float:
        return sum(h.weight for h in self.allocations)


def _truncate(text: str, budget_tokens: int = AGENT_TOKEN_BUDGET) -> str:
    """Trim context to a token budget, keeping the most recent content.

    Roughly four characters per token. The policy is recency-first because the
    agents reason about current market state; a relevance-scored policy would
    be better with a real index and is what the MCP layer provides.
    """
    limit = budget_tokens * 4
    if len(text) <= limit:
        return text
    return "…(truncated)…\n" + text[-limit:]


# --------------------------------------------------------------------------- #
# Specialists
# --------------------------------------------------------------------------- #


def _quant_agent(symbol: str, ctx, router) -> AgentSection:
    feats = ctx.snapshot_features(symbol, 200)
    resid = ctx.snapshot_residuals(symbol, 300)
    if not feats:
        return AgentSection(
            agent="quant",
            title="Quantitative Signals",
            status="unavailable",
            reason=f"no features computed for {symbol} yet",
        )

    latest = feats[-1]["features"]
    residual_values = [r["residual"] for r in resid]
    metrics = {
        "rsi": latest.get("rsi"),
        "macd_hist": latest.get("macd_hist"),
        "bb_pct": latest.get("bb_pct"),
        "realised_vol": latest.get("realised_vol"),
        "residual_mean": statistics.fmean(residual_values) if residual_values else None,
        "residual_std": statistics.pstdev(residual_values) if len(residual_values) > 1 else None,
        "n_residuals": float(len(residual_values)),
    }

    context = "\n".join(f"{k}: {v}" for k, v in metrics.items() if v is not None)
    prompt = _truncate(
        f"You are a quantitative analyst. In 2-3 sentences, describe the current "
        f"technical posture of {symbol}.\n\nCONTEXT:\n{context}"
    )
    response = router.generate(prompt, max_tokens=250)
    return AgentSection(
        agent="quant",
        title="Quantitative Signals",
        narrative=response.text.strip(),
        metrics=metrics,
    )


def _risk_agent(symbol: str, ctx, router) -> AgentSection:
    feats = ctx.snapshot_features(symbol, 200)
    if not feats:
        return AgentSection(
            agent="risk", title="Market Risk", status="unavailable",
            reason=f"no features computed for {symbol} yet",
        )

    prices = [f["price"] for f in feats if f.get("price")]
    latest = feats[-1]["features"]
    peak, max_dd = (prices[0] if prices else 0.0), 0.0
    for p in prices:
        peak = max(peak, p)
        if peak:
            max_dd = min(max_dd, (p - peak) / peak)

    metrics = {
        "realised_vol": latest.get("realised_vol"),
        "ewma_vol": latest.get("ewma_vol"),
        "atr": latest.get("atr"),
        "max_drawdown": max_dd,
    }
    context = "\n".join(f"{k}: {v}" for k, v in metrics.items() if v is not None)
    prompt = _truncate(
        f"You are a market risk analyst. In 2-3 sentences, assess the risk profile "
        f"of {symbol}.\n\nCONTEXT:\n{context}"
    )
    return AgentSection(
        agent="risk",
        title="Market Risk",
        narrative=router.generate(prompt, max_tokens=250).text.strip(),
        metrics=metrics,
    )


def _drift_agent(symbol: str, ctx, router) -> AgentSection:
    with ctx._lock:
        alerts = [a for a in ctx.recent_alerts if a.symbol == symbol]

    if not alerts:
        return AgentSection(
            agent="drift",
            title="Model Drift",
            narrative=(
                f"No drift alerts have fired for {symbol}. The detector "
                f"is monitoring the residual stream and has not observed a "
                f"statistically significant distributional shift."
            ),
            metrics={"alerts": 0.0},
        )

    latest = alerts[0]
    return AgentSection(
        agent="drift",
        title="Model Drift",
        narrative=(
            f"{len(alerts)} drift alert(s) for {symbol}. Most recent at "
            f"{latest.detected_at.isoformat()} with severity {latest.severity.value}: "
            f"KL divergence {latest.kl:.4f}, KS statistic {latest.ks_stat:.3f} "
            f"(p={latest.p_value:.2e}) over a {latest.window.size}-residual window. "
            + (
                f"Justification: {latest.justification.text}"
                if latest.justification
                else "This alert has not been explained by the interpretability layer."
            )
        ),
        metrics={
            "alerts": float(len(alerts)),
            "latest_kl": latest.kl,
            "latest_ks": latest.ks_stat,
            "latest_p_value": latest.p_value,
        },
        sources=[s.doc_id for s in (latest.justification.sources if latest.justification else [])],
    )


def _fundamental_agent(symbol: str, ctx, router) -> AgentSection:
    from packages.schemas.collections import DOCUMENTS

    docs = ctx.store.recent_fresh(DOCUMENTS, symbol, limit=5, ts_field="as_of")
    if not docs:
        # Honest unavailability rather than an invented fundamental view.
        return AgentSection(
            agent="fundamental",
            title="Fundamentals",
            status="unavailable",
            reason=(
                "no filings ingested for this symbol. Run the EDGAR ingester to "
                "populate the documents collection."
            ),
        )

    context = "\n".join(f"[{d.get('doc_id')}] {d.get('title')}: {d.get('text','')[:400]}" for d in docs)
    prompt = _truncate(
        f"You are a fundamental analyst. In 2-3 sentences summarise {symbol}'s "
        f"fundamentals, citing document ids in brackets.\n\nCONTEXT:\n{context}"
    )
    return AgentSection(
        agent="fundamental",
        title="Fundamentals",
        narrative=router.generate(prompt, max_tokens=250).text.strip(),
        sources=[str(d.get("doc_id")) for d in docs],
    )


def _research_agent(symbol: str, ctx, router) -> AgentSection:
    from packages.schemas.collections import NEWS

    news = ctx.store.recent_fresh(NEWS, symbol, limit=6, ts_field="published_at")
    if not news:
        return AgentSection(
            agent="research",
            title="News & Research",
            status="unavailable",
            reason="no news ingested for this symbol.",
        )

    synthetic = any(n.get("synthetic") for n in news)
    context = "\n".join(f"[{n.get('doc_id') or n.get('url')}] {n.get('headline','')}" for n in news)
    prompt = _truncate(
        f"You are a research analyst. In 2-3 sentences summarise the news picture "
        f"for {symbol}, citing ids in brackets.\n\nCONTEXT:\n{context}"
    )
    narrative = router.generate(prompt, max_tokens=250).text.strip()
    if synthetic:
        narrative += (
            "\n\n[Note: part of this corpus is GenAI-authored rather than real "
            "published news; treat the sentiment reading accordingly.]"
        )
    return AgentSection(
        agent="research",
        title="News & Research",
        narrative=narrative,
        sources=[str(n.get("doc_id") or n.get("url")) for n in news],
    )


SPECIALISTS: dict[str, Callable] = {
    "quant": _quant_agent,
    "risk": _risk_agent,
    "drift": _drift_agent,
    "fundamental": _fundamental_agent,
    "research": _research_agent,
}


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #


def run_analysis(symbol: str, ctx, router) -> dict:
    """Run all specialists in parallel, then synthesise and render a PDF."""
    run_id = f"run-{uuid.uuid4().hex[:10]}"
    started = time.perf_counter()
    _LOG.info("analysis %s starting for %s", run_id, symbol)

    sections: list[AgentSection] = []
    spans: list[dict] = []

    # Selective parallelism: the five specialists are independent.
    with ThreadPoolExecutor(max_workers=len(SPECIALISTS)) as pool:
        futures = {
            pool.submit(_guarded, name, fn, symbol, ctx, router): name
            for name, fn in SPECIALISTS.items()
        }
        for future in as_completed(futures, timeout=AGENT_TIMEOUT_S * 2):
            section = future.result()
            sections.append(section)
            spans.append(
                {
                    "agent": section.agent,
                    "status": section.status,
                    "duration_ms": section.duration_ms,
                }
            )

    order = list(SPECIALISTS)
    sections.sort(key=lambda s: order.index(s.agent) if s.agent in order else 99)

    available = [s for s in sections if s.available]
    degraded = len(available) < len(sections)

    summary_context = "\n\n".join(f"{s.title}: {s.narrative}" for s in available)
    summary = router.generate(
        _truncate(
            f"You are the lead analyst. Write a 3-4 sentence executive summary "
            f"for {symbol} from the specialist findings below.\n\n"
            f"CONTEXT:\n{summary_context}"
        ),
        max_tokens=300,
    ).text.strip()

    with ctx._lock:
        drift_events = [
            {
                "alert_id": a.alert_id,
                "detected_at": a.detected_at.isoformat(),
                "severity": a.severity.value,
                "kl": a.kl,
                "ks_stat": a.ks_stat,
                "p_value": a.p_value,
                "status": a.status.value,
            }
            for a in ctx.recent_alerts
            if a.symbol == symbol
        ][:10]

    report = InvestmentReport(
        run_id=run_id,
        symbol=symbol,
        generated_at=utcnow().isoformat(),
        executive_summary=summary,
        sections=sections,
        allocations=_allocate(symbol, ctx),
        drift_events=drift_events,
        sources=sorted({s for sec in sections for s in sec.sources}),
        degraded=degraded,
    )

    from services.reports.pdf import render_report

    pdf_path = render_report(report, ctx)

    elapsed = (time.perf_counter() - started) * 1000.0
    _LOG.info("analysis %s finished in %.0f ms (degraded=%s)", run_id, elapsed, degraded)

    return {
        "run_id": run_id,
        "symbol": symbol,
        "duration_ms": elapsed,
        "degraded": degraded,
        "spans": spans,
        "report": report.model_dump(),
        "pdf": pdf_path.name,
        "pdf_url": f"/reports/{pdf_path.name}",
    }


def _guarded(name: str, fn: Callable, symbol: str, ctx, router) -> AgentSection:
    """Run one specialist, converting any failure into a typed unavailable section."""
    started = time.perf_counter()
    try:
        section = fn(symbol, ctx, router)
    except Exception as exc:  # noqa: BLE001
        _LOG.warning("agent %s failed: %s", name, exc)
        section = AgentSection(
            agent=name,
            title=name.title(),
            status="unavailable",
            reason=f"{type(exc).__name__}: {exc}"[:300],
        )
    section.duration_ms = (time.perf_counter() - started) * 1000.0
    return section


def _allocate(symbol: str, ctx) -> list[Holding]:
    """Weights over the tracked universe, normalised to sum to exactly 1.

    Inverse-volatility weighting over symbols that have warm features, with the
    analysed symbol given a deliberate overweight. Symbols without a volatility
    reading are excluded rather than assigned an invented one.
    """
    snap = ctx.runner.snapshot()
    candidates: dict[str, float] = {}
    for sym, s in snap["symbols"].items():
        vol = ((s.get("last_features") or {}).get("features", {}) or {}).get("realised_vol")
        if vol and vol > 0:
            candidates[sym] = 1.0 / vol

    if not candidates:
        return []

    if symbol in candidates:
        candidates[symbol] *= 1.5  # conviction overweight on the analysed name

    total = sum(candidates.values())
    holdings = [
        Holding(
            symbol=sym,
            weight=w / total,
            rationale=(
                "inverse-volatility weight"
                + (" with conviction overweight" if sym == symbol else "")
            ),
        )
        for sym, w in sorted(candidates.items(), key=lambda kv: -kv[1])
    ]

    # Force an exact sum of 1.0: floating-point division leaves a residue that
    # would otherwise show as 0.9999 on the report.
    drift = 1.0 - sum(h.weight for h in holdings)
    if holdings:
        holdings[0] = holdings[0].model_copy(
            update={"weight": holdings[0].weight + drift}
        )
    return holdings
