"""Ingest real filings metadata and real news into the document store.

Feeds the interpretability path (drift justification) and the Fundamental and
Research agents. Without this they correctly report ``unavailable`` rather than
inventing content, which is honest but leaves the demo without citations.

Two real sources, no synthetic corpus:

* **SEC EDGAR submissions API** — filing history per company (form type,
  filing date, accession number, primary document). Uses a compliant
  User-Agent and throttles to SEC's published limit, with exponential backoff
  on 429/503.
* **Yahoo Finance news** via ``yfinance`` — headlines and publishers for a
  ticker.

Every document carries ``synthetic: false``. If a synthetic corpus is ever
added it must set that flag, and the agents surface it — see
``docs/MOCKS.md``.

    python -m services.ingest.documents --symbols AAPL,MSFT --limit 12
"""

from __future__ import annotations

import argparse
import json
import logging
import random
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from packages.schemas.provenance import utcnow

_LOG = logging.getLogger("documents")

SEC_TICKER_MAP = "https://www.sec.gov/files/company_tickers.json"
SEC_SUBMISSIONS = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
# SEC publishes a 10 requests/second limit; stay under it.
REQUEST_DELAY_S = 0.15
MAX_RETRIES = 5
CACHE_DIR = Path("data/cache")


def _get_json(url: str, user_agent: str) -> dict:
    """GET with SEC-compliant headers and exponential backoff with jitter."""
    delay = 1.0
    last: Exception | None = None

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            request = urllib.request.Request(
                url, headers={"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"}
            )
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read()
                if response.headers.get("Content-Encoding") == "gzip":
                    import gzip

                    raw = gzip.decompress(raw)
                time.sleep(REQUEST_DELAY_S)
                return json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            last = exc
            if exc.code in (429, 503):
                # Jitter matters: without it, parallel clients retry in lockstep
                # and reproduce the burst that triggered the throttle.
                wait = delay + random.uniform(0, delay * 0.5)
                _LOG.warning(
                    "SEC returned %d; backing off %.1fs (attempt %d/%d)",
                    exc.code, wait, attempt, MAX_RETRIES,
                )
                time.sleep(wait)
                delay *= 2
                continue
            raise
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(delay)
            delay *= 2

    raise RuntimeError(f"giving up on {url} after {MAX_RETRIES} attempts: {last}")


def _cik_map(user_agent: str) -> dict[str, int]:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache = CACHE_DIR / "company_tickers.json"
    if cache.exists():
        raw = json.loads(cache.read_text(encoding="utf-8"))
    else:
        raw = _get_json(SEC_TICKER_MAP, user_agent)
        cache.write_text(json.dumps(raw), encoding="utf-8")
    return {str(v["ticker"]).upper(): int(v["cik_str"]) for v in raw.values()}


def fetch_filings(symbol: str, user_agent: str, *, limit: int = 10) -> list[dict]:
    """Recent filings for one symbol from the SEC submissions API."""
    cik_map = _cik_map(user_agent)
    cik = cik_map.get(symbol.upper())
    if cik is None:
        _LOG.warning("%s is not in the SEC ticker map; skipping filings", symbol)
        return []

    data = _get_json(SEC_SUBMISSIONS.format(cik=cik), user_agent)
    recent = data.get("filings", {}).get("recent", {})
    forms = recent.get("form", [])
    dates = recent.get("filingDate", [])
    accessions = recent.get("accessionNumber", [])
    docs = recent.get("primaryDocument", [])
    descriptions = recent.get("primaryDocDescription", [])

    company = data.get("name", symbol)
    out: list[dict] = []
    for i in range(min(limit, len(forms))):
        accession = accessions[i].replace("-", "")
        url = (
            f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession}/{docs[i]}"
            if i < len(docs) and docs[i]
            else None
        )
        out.append(
            {
                "doc_id": f"sec:{accessions[i]}",
                "symbol": symbol.upper(),
                "cik": cik,
                "title": f"{company} — {forms[i]} filed {dates[i]}",
                "form_type": forms[i],
                "filed_at": dates[i],
                "accession": accessions[i],
                "url": url,
                "text": (
                    f"{company} filed a {forms[i]} with the SEC on {dates[i]}. "
                    f"{descriptions[i] if i < len(descriptions) else ''} "
                    f"Accession {accessions[i]}."
                ).strip(),
                "as_of": utcnow().isoformat(),
                "synthetic": False,
            }
        )
    return out


def fetch_news(symbol: str, *, limit: int = 10) -> list[dict]:
    """Recent news for one symbol via yfinance. Real published items."""
    try:
        import yfinance as yf

        items = yf.Ticker(symbol).news or []
    except Exception as exc:  # noqa: BLE001
        _LOG.warning("news fetch failed for %s: %s", symbol, exc)
        return []

    out: list[dict] = []
    for item in items[:limit]:
        content = item.get("content", item)
        title = content.get("title") or item.get("title")
        if not title:
            continue
        published = (
            content.get("pubDate")
            or content.get("displayTime")
            or utcnow().isoformat()
        )
        url = (
            (content.get("canonicalUrl") or {}).get("url")
            if isinstance(content.get("canonicalUrl"), dict)
            else item.get("link")
        )
        out.append(
            {
                "doc_id": f"news:{item.get('id', abs(hash(title)))}",
                "symbol": symbol.upper(),
                "headline": title,
                "title": title,
                "text": (content.get("summary") or content.get("description") or title)[:1200],
                "body": (content.get("summary") or content.get("description") or title)[:1200],
                "publisher": (content.get("provider") or {}).get("displayName")
                if isinstance(content.get("provider"), dict)
                else item.get("publisher"),
                "url": url,
                "published_at": str(published),
                # Sentiment stays None until a real scorer runs; 0.0 would be
                # indistinguishable from a genuine neutral reading.
                "sentiment": None,
                "synthetic": False,
            }
        )
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ingest filings and news.")
    parser.add_argument("--symbols", required=True)
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--skip-filings", action="store_true")
    parser.add_argument("--skip-news", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(name)s | %(message)s")

    from services.config import build_document_db, get_settings
    from services.db.local_store import DOCUMENTS, NEWS

    settings = get_settings()
    user_agent = settings.sec_user_agent or ""
    if not args.skip_filings and "@" not in user_agent:
        print(
            "ERROR: SEC_USER_AGENT must be '<name> <email>' for EDGAR requests. "
            "Set it in .env, or pass --skip-filings.",
            file=sys.stderr,
        )
        return 2

    store = build_document_db(settings)
    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]

    totals = {"filings": 0, "news": 0}
    for symbol in symbols:
        if not args.skip_filings:
            try:
                filings = fetch_filings(symbol, user_agent, limit=args.limit)
                for doc in filings:
                    store.upsert(DOCUMENTS, {"doc_id": doc["doc_id"]}, doc)
                totals["filings"] += len(filings)
                _LOG.info("%s: %d filing(s)", symbol, len(filings))
            except Exception as exc:  # noqa: BLE001
                _LOG.warning("filings failed for %s: %s", symbol, exc)

        if not args.skip_news:
            news = fetch_news(symbol, limit=args.limit)
            for doc in news:
                store.upsert(NEWS, {"doc_id": doc["doc_id"]}, doc)
            totals["news"] += len(news)
            _LOG.info("%s: %d news item(s)", symbol, len(news))

    print(
        f"\ningested {totals['filings']} filing(s) and {totals['news']} news item(s) "
        f"for {len(symbols)} symbol(s) into {store.engine}"
    )
    store.close()
    return 0 if (totals["filings"] or totals["news"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
