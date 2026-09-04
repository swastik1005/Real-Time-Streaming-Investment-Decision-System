"""Explain a drift alert from retrieved documents, or mark it unexplained.

Report claim C-20. The distinction that matters: this is an *interpretability*
path, not a text generator. It retrieves documents for the symbol inside the
drift window, asks the model to explain the anomaly using only those documents,
and then **verifies the answer cites at least one of them**.

An answer with no citations is rejected and retried once. If the retry also
fails to cite, the alert is marked ``unexplained`` and shown that way on the
dashboard. Letting an uncited answer through would turn the feature from
"LLM-driven news justification" into a hallucination generator that is
indistinguishable from the real thing at a glance.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from packages.schemas.alerts import DriftAlert, Justification, Source
from services.llm.router import LLMRouter

_LOG = logging.getLogger("justify")

MAX_CONTEXT_DOCS = 6
MAX_DOC_CHARS = 900


@dataclass(slots=True)
class RetrievedDoc:
    doc_id: str
    title: str
    text: str
    symbol: str
    published_at: str | None = None
    url: str | None = None
    synthetic: bool = False


class DocumentRetriever:
    """Retrieves documents for a symbol from the document store.

    Deliberately simple lexical scoring rather than embeddings: the local
    profile must run with no API key and no model download, and for a corpus of
    a few hundred documents keyed by symbol this is sufficient. The MCP layer
    replaces it with a real index when one is available.
    """

    def __init__(self, store) -> None:
        self._store = store

    def retrieve(self, symbol: str, *, query: str = "", limit: int = MAX_CONTEXT_DOCS) -> list[RetrievedDoc]:
        from packages.schemas.collections import DOCUMENTS, NEWS

        docs: list[RetrievedDoc] = []
        for collection, ts_field in ((NEWS, "published_at"), (DOCUMENTS, "as_of")):
            for row in self._store.recent_fresh(
                collection, symbol, limit=limit * 2, ts_field=ts_field
            ):
                docs.append(
                    RetrievedDoc(
                        doc_id=row.get("doc_id") or row.get("url") or f"{collection}:{row.get('title','?')}",
                        title=row.get("title") or row.get("headline") or "untitled",
                        text=(row.get("body") or row.get("text") or "")[:MAX_DOC_CHARS],
                        symbol=symbol,
                        published_at=row.get(ts_field),
                        url=row.get("url"),
                        synthetic=bool(row.get("synthetic", False)),
                    )
                )

        if query:
            terms = {t.lower() for t in re.findall(r"\w+", query) if len(t) > 3}
            docs.sort(
                key=lambda d: sum(
                    1 for t in terms if t in (d.title + " " + d.text).lower()
                ),
                reverse=True,
            )
        return docs[:limit]


def _build_prompt(alert: DriftAlert, docs: list[RetrievedDoc]) -> str:
    context = "\n\n".join(
        f"[{d.doc_id}] {d.title}\n{d.text}" for d in docs
    )
    return f"""You are a market analyst explaining a statistical anomaly.

A drift detector flagged a change in the distribution of model prediction
errors for {alert.symbol}.

EVIDENCE:
- symbol: {alert.symbol}
- detected at: {alert.detected_at.isoformat()}
- severity: {alert.severity.value}
- KL divergence: {alert.kl:.4f}
- KS statistic: {alert.ks_stat:.4f} (p = {alert.p_value:.2e})
- window: {alert.window.start.isoformat()} to {alert.window.end.isoformat()}

Explain in 2-4 sentences what may have caused this, using ONLY the documents
below. Cite every claim with its bracketed document id, e.g. [doc-123].
If the documents do not explain the anomaly, say so explicitly and cite the
documents you did consult. Do not speculate beyond the documents.

CONTEXT:
{context}
"""


def _extract_citations(text: str, docs: list[RetrievedDoc]) -> list[Source]:
    """Find which retrieved documents the answer actually cited."""
    cited_ids = set(re.findall(r"\[([^\]]+)\]", text))
    return [
        Source(doc_id=d.doc_id, title=d.title, url=d.url)
        for d in docs
        if d.doc_id in cited_ids
    ]


def justify_alert(
    alert: DriftAlert,
    retriever: DocumentRetriever,
    router: LLMRouter,
    *,
    max_attempts: int = 2,
) -> DriftAlert:
    """Return the alert with a grounded justification, or marked unexplained."""
    docs = retriever.retrieve(
        alert.symbol, query=f"{alert.symbol} price move volatility news"
    )

    if not docs:
        _LOG.info(
            "no documents retrieved for %s; marking alert unexplained rather "
            "than generating an ungrounded narrative",
            alert.symbol,
        )
        return alert.mark_unexplained()

    prompt = _build_prompt(alert, docs)

    for attempt in range(1, max_attempts + 1):
        try:
            response = router.generate(prompt, max_tokens=400)
        except Exception as exc:  # noqa: BLE001
            _LOG.warning("generation failed for %s: %s", alert.symbol, exc)
            return alert.mark_unexplained()

        sources = _extract_citations(response.text, docs)
        if sources:
            _LOG.info(
                "explained %s with %d citation(s) via %s%s",
                alert.symbol,
                len(sources),
                response.provider,
                " (cached)" if response.cached else "",
            )
            return alert.with_justification(
                Justification(text=response.text.strip(), sources=sources)
            )

        _LOG.warning(
            "attempt %d/%d for %s produced no citations; %s",
            attempt,
            max_attempts,
            alert.symbol,
            "retrying with an explicit instruction" if attempt < max_attempts else "giving up",
        )
        prompt += (
            "\n\nYOUR PREVIOUS ANSWER CITED NO DOCUMENTS AND WAS REJECTED. "
            "You must cite at least one document id in square brackets."
        )

    return alert.mark_unexplained()
