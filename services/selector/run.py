"""Initial Selector: reduce the full US equity universe to a tradeable subset.

Needs only HTTPS and disk — no broker, no database server.

The universe source is the **SEC company tickers JSON**, which is the real
listing of every SEC-registered company with a ticker. The ">10,000 equities"
figure the report cites is therefore a measured ``source_count``, not a literal
in the code. If the fetch fails the run aborts: falling back to a hand-written
array is exactly the defect this subsystem exists to remove.

Filters run in a fixed order, each logging how many symbols it removed, so the
funnel is inspectable rather than a single before/after number. Filters that
need price history are skipped for symbols with no coverage, and the skip is
reported — thin coverage is a fact about the data, not something to paper over.

The long-term trend leg lives here: membership in the universe is decided by
slow-moving structural signals (liquidity, volatility band, trend score). The
streaming layer may only *rank within* this set, never add to it.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import statistics
import sys
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from packages.schemas.provenance import utcnow

_LOG = logging.getLogger("selector")

SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
CACHE_DIR = Path("data/cache")
CACHE_FILE = CACHE_DIR / "company_tickers.json"


class SelectorError(RuntimeError):
    """Selection cannot proceed. Never degraded into a hardcoded list."""


@dataclass(slots=True)
class FilterStep:
    """One stage of the funnel."""

    name: str
    description: str
    before: int
    after: int
    skipped_no_data: int = 0

    @property
    def removed(self) -> int:
        return self.before - self.after

    def render(self) -> str:
        pct = (self.removed / self.before * 100) if self.before else 0.0
        note = f"  ({self.skipped_no_data} skipped: no price history)" if self.skipped_no_data else ""
        return (
            f"  {self.name:<22} {self.before:>7,} -> {self.after:>6,}"
            f"   removed {self.removed:>6,} ({pct:>5.1f}%){note}"
        )


@dataclass(slots=True)
class SymbolScore:
    """Per-symbol metrics computed from real OHLCV history."""

    symbol: str
    bars: int
    median_dollar_volume: float | None = None
    realised_vol: float | None = None
    atr_pct: float | None = None
    max_drawdown: float | None = None
    downside_deviation: float | None = None
    trend_score: float | None = None
    composite: float | None = None


@dataclass(slots=True)
class UniverseResult:
    universe_id: str
    as_of: str
    params: dict
    source_count: int
    symbols: list[str]
    scores: dict[str, dict]
    funnel: list[FilterStep]
    rejected_count: int
    coverage_note: str

    def to_document(self) -> dict:
        return {
            "universe_id": self.universe_id,
            "as_of": self.as_of,
            "params": self.params,
            "source_count": self.source_count,
            "symbols": self.symbols,
            "scores": self.scores,
            "funnel": [asdict(f) for f in self.funnel],
            "rejected_count": self.rejected_count,
            "coverage_note": self.coverage_note,
        }


# --------------------------------------------------------------------------- #
# Universe source
# --------------------------------------------------------------------------- #


def fetch_sec_universe(*, user_agent: str, refresh: bool = False) -> list[dict]:
    """Fetch (and cache) the SEC company-tickers listing.

    SEC policy requires a descriptive User-Agent carrying a contact address;
    requests without one are refused, so an unset value is an error here rather
    than a silently anonymous request.
    """
    if not user_agent or "@" not in user_agent:
        raise SelectorError(
            "SEC_USER_AGENT must be set to '<name> <email>' — SEC policy requires "
            "a contact address on every request. Set it in .env."
        )

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    if CACHE_FILE.exists() and not refresh:
        _LOG.info("using cached SEC listing at %s", CACHE_FILE)
        raw = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    else:
        _LOG.info("fetching SEC company tickers from %s", SEC_TICKERS_URL)
        request = urllib.request.Request(
            SEC_TICKERS_URL, headers={"User-Agent": user_agent}
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = json.loads(response.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise SelectorError(
                f"could not fetch the SEC listing ({exc}). The selector will not "
                f"fall back to a hardcoded ticker list; fix connectivity or point "
                f"--cache at a previously downloaded copy."
            ) from exc
        CACHE_FILE.write_text(json.dumps(raw), encoding="utf-8")

    companies = [
        {"ticker": str(v["ticker"]).upper(), "title": v.get("title", ""), "cik": v.get("cik_str")}
        for v in raw.values()
        if v.get("ticker")
    ]
    if not companies:
        raise SelectorError("SEC listing parsed to zero companies")
    return companies


# --------------------------------------------------------------------------- #
# Metrics from real OHLCV
# --------------------------------------------------------------------------- #


def score_symbol(symbol: str, bars: list[dict]) -> SymbolScore:
    """Compute liquidity, volatility, risk and trend metrics from real bars."""
    score = SymbolScore(symbol=symbol, bars=len(bars))
    if len(bars) < 20:
        return score

    closes = [float(b["close"]) for b in bars]
    highs = [float(b["high"]) for b in bars]
    lows = [float(b["low"]) for b in bars]
    volumes = [float(b["volume"]) for b in bars]

    # Liquidity: median dollar volume is robust to the single huge print that
    # would flatter a mean.
    score.median_dollar_volume = statistics.median(
        c * v for c, v in zip(closes, volumes)
    )

    log_returns = [
        math.log(b / a) for a, b in zip(closes, closes[1:]) if a > 0 and b > 0
    ]
    if len(log_returns) >= 2:
        score.realised_vol = statistics.pstdev(log_returns)
        downside = [r for r in log_returns if r < 0]
        # Downside deviation, not plain stdev: upside dispersion is not risk.
        score.downside_deviation = (
            math.sqrt(sum(r * r for r in downside) / len(log_returns))
            if downside
            else 0.0
        )

    true_ranges = [
        max(h - l, abs(h - pc), abs(l - pc))
        for h, l, pc in zip(highs[1:], lows[1:], closes[:-1])
    ]
    if true_ranges and closes[-1] > 0:
        score.atr_pct = statistics.fmean(true_ranges) / closes[-1]

    peak = closes[0]
    worst = 0.0
    for c in closes:
        peak = max(peak, c)
        if peak > 0:
            worst = min(worst, (c - peak) / peak)
    score.max_drawdown = worst

    # Trend score: normalised slope of a long EMA. This is the long-term leg of
    # the two-level strategy -- it decides *membership*, and the streaming
    # layer may only rank within the result.
    span = min(len(closes), 200)
    alpha = 2.0 / (span + 1.0)
    ema = closes[0]
    ema_path = []
    for c in closes:
        ema += alpha * (c - ema)
        ema_path.append(ema)
    if len(ema_path) > 1 and ema_path[0] > 0:
        score.trend_score = (ema_path[-1] - ema_path[0]) / ema_path[0]

    return score


def composite_score(s: SymbolScore, weights: dict[str, float]) -> float | None:
    """Blend the metrics into one ranking number.

    Returns ``None`` when the inputs are missing rather than substituting zero,
    so a symbol with no history sorts as unknown rather than as mediocre.
    """
    if s.trend_score is None or s.realised_vol is None or s.median_dollar_volume is None:
        return None

    liquidity_term = math.log10(max(s.median_dollar_volume, 1.0))
    # Volatility enters negatively: for a given trend, calmer is preferred.
    vol_term = -(s.realised_vol or 0.0) * 100.0
    drawdown_term = (s.max_drawdown or 0.0) * 10.0

    return (
        weights.get("trend", 1.0) * (s.trend_score or 0.0) * 100.0
        + weights.get("liquidity", 1.0) * liquidity_term
        + weights.get("volatility", 1.0) * vol_term
        + weights.get("drawdown", 1.0) * drawdown_term
    )


# --------------------------------------------------------------------------- #
# The funnel
# --------------------------------------------------------------------------- #


def select(
    *,
    companies: list[dict],
    history: dict[str, list[dict]],
    target_size: int,
    min_dollar_volume: float,
    max_realised_vol: float,
    min_bars: int,
    weights: dict[str, float],
    exclude_suffixes: tuple[str, ...] = ("-W", "-U", "-R", ".W", ".U"),
) -> UniverseResult:
    """Run the selection funnel and return the resulting universe."""
    source_count = len(companies)
    funnel: list[FilterStep] = []

    symbols = [c["ticker"] for c in companies]

    # 1. Structural exclusions: warrants, units, rights are not common equity.
    before = len(symbols)
    symbols = [
        s for s in symbols
        if not any(s.endswith(x) for x in exclude_suffixes) and s.isalpha() and len(s) <= 5
    ]
    funnel.append(
        FilterStep("tradeable_common", "drop warrants/units/rights and odd tickers", before, len(symbols))
    )

    # 2. Price coverage. Everything after this needs history.
    before = len(symbols)
    covered = [s for s in symbols if len(history.get(s, [])) >= min_bars]
    funnel.append(
        FilterStep(
            "price_coverage",
            f"require >= {min_bars} bars of OHLCV",
            before,
            len(covered),
            skipped_no_data=before - len(covered),
        )
    )
    symbols = covered

    scores = {s: score_symbol(s, history[s]) for s in symbols}

    # 3. Liquidity.
    before = len(symbols)
    symbols = [
        s for s in symbols
        if (scores[s].median_dollar_volume or 0.0) >= min_dollar_volume
    ]
    funnel.append(
        FilterStep("liquidity", f"median dollar volume >= {min_dollar_volume:,.0f}", before, len(symbols))
    )

    # 4. Volatility band.
    before = len(symbols)
    symbols = [s for s in symbols if (scores[s].realised_vol or 1.0) <= max_realised_vol]
    funnel.append(
        FilterStep("volatility_band", f"realised vol <= {max_realised_vol}", before, len(symbols))
    )

    # 5. Composite ranking and truncation to the target size.
    for s in symbols:
        scores[s].composite = composite_score(scores[s], weights)
    ranked = sorted(
        (s for s in symbols if scores[s].composite is not None),
        key=lambda s: scores[s].composite,  # type: ignore[arg-type,return-value]
        reverse=True,
    )
    before = len(symbols)
    selected = ranked[:target_size]
    funnel.append(
        FilterStep("composite_rank", f"top {target_size} by composite score", before, len(selected))
    )

    coverage_note = (
        f"{len(history)} symbol(s) had OHLCV history available out of "
        f"{source_count:,} in the SEC listing. Coverage is limited to the "
        f"replay fixtures on disk, so the funnel's later stages operate on that "
        f"subset; source_count is the real listing size."
    )

    return UniverseResult(
        universe_id=f"u-{utcnow().strftime('%Y%m%dT%H%M%SZ')}",
        as_of=utcnow().isoformat(),
        params={
            "target_size": target_size,
            "min_dollar_volume": min_dollar_volume,
            "max_realised_vol": max_realised_vol,
            "min_bars": min_bars,
            "weights": weights,
        },
        source_count=source_count,
        symbols=selected,
        scores={s: asdict(scores[s]) for s in selected},
        funnel=funnel,
        rejected_count=source_count - len(selected),
        coverage_note=coverage_note,
    )


def load_history(data_dir: Path) -> dict[str, list[dict]]:
    """Load OHLCV from the same replay CSVs the pipeline uses."""
    from services.ingest.csv_source import load_directory

    try:
        report = load_directory(data_dir)
    except Exception as exc:  # noqa: BLE001
        raise SelectorError(f"could not load price history from {data_dir}: {exc}") from exc

    out: dict[str, list[dict]] = {}
    for tick in report.ticks:
        out.setdefault(tick.symbol, []).append(
            {
                "event_ts": tick.event_ts.isoformat(),
                "open": tick.open,
                "high": tick.high,
                "low": tick.low,
                "close": tick.close,
                "volume": tick.volume,
            }
        )
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the tradeable universe.")
    parser.add_argument("--data-dir", type=Path, default=Path("data/replay"))
    parser.add_argument("--target-size", type=int, default=50)
    parser.add_argument("--min-dollar-volume", type=float, default=1_000_000.0)
    parser.add_argument("--max-realised-vol", type=float, default=0.05)
    parser.add_argument("--min-bars", type=int, default=20)
    parser.add_argument("--refresh", action="store_true", help="Re-download the SEC listing.")
    parser.add_argument("--dry-run", action="store_true", help="Print the funnel, persist nothing.")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(name)s | %(message)s")

    from services.config import get_settings

    settings = get_settings()
    user_agent = settings.sec_user_agent or ""

    try:
        companies = fetch_sec_universe(user_agent=user_agent, refresh=args.refresh)
        history = load_history(args.data_dir)
    except SelectorError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    result = select(
        companies=companies,
        history=history,
        target_size=args.target_size,
        min_dollar_volume=args.min_dollar_volume,
        max_realised_vol=args.max_realised_vol,
        min_bars=args.min_bars,
        weights={"trend": 1.0, "liquidity": 1.0, "volatility": 1.0, "drawdown": 1.0},
    )

    print(f"\nInitial Selector — universe {result.universe_id}")
    print(f"source_count (SEC listing): {result.source_count:,}\n")
    print(f"  {'filter':<22} {'before':>7}    {'after':>6}")
    print("  " + "-" * 74)
    for step in result.funnel:
        print(step.render())

    print(f"\n  selected {len(result.symbols)} symbol(s): {', '.join(result.symbols)}")
    print(f"\n  {result.coverage_note}")

    if result.symbols:
        print(f"\n  {'symbol':<8}{'composite':>11}{'trend':>10}{'vol':>10}{'$vol (med)':>16}{'maxDD':>9}")
        print("  " + "-" * 64)
        for s in result.symbols:
            sc = result.scores[s]
            print(
                f"  {s:<8}{sc['composite']:>11.3f}{sc['trend_score']:>10.4f}"
                f"{sc['realised_vol']:>10.5f}{sc['median_dollar_volume']:>16,.0f}"
                f"{sc['max_drawdown']:>9.3f}"
            )

    if args.dry_run:
        print("\n(dry run — nothing persisted)")
        return 0

    from services.config import build_document_db
    from services.db.local_store import UNIVERSES

    store = build_document_db(settings)
    store.insert(UNIVERSES, result.to_document())
    print(f"\n  persisted to '{UNIVERSES}' ({store.engine})")
    store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
