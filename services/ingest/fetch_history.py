"""Fetch real OHLCV history into timestamped CSVs for the replay producer.

This is the one-off step that gives the system a genuine US-equities data set.
Report Appendix B states historical OHLCV is sourced from Yahoo Finance and
replayed from timestamped CSVs; this script is what makes that true (see
docs/REPORT_CORRECTIONS.md A-3, which records that neither the Yahoo path nor
the Polygon path previously existed).

Deliberately *not* part of the running pipeline: it is run ahead of time and
its output committed as fixtures, so a replay is byte-identical on every
machine and grading is reproducible without network access.

Usage::

    python -m services.ingest.fetch_history --symbols AAPL,MSFT --interval 1m --period 5d

Yahoo's intraday retention limits what can be asked for: 1m data reaches back
about 7 days, 5m about 60. Requesting more silently returns less, so the
script reports exactly what it received rather than what was asked for.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

DEFAULT_OUT = Path("data/replay")

# Yahoo's documented intraday retention, in days. Used to warn before a request
# rather than letting the caller wonder why a 30d 1m pull came back short.
MAX_PERIOD_DAYS: dict[str, int] = {
    "1m": 7,
    "2m": 60,
    "5m": 60,
    "15m": 60,
    "30m": 60,
    "60m": 730,
    "1h": 730,
}


@dataclass(frozen=True, slots=True)
class FetchResult:
    """What actually came back for one symbol."""

    symbol: str
    rows: int
    first_ts: str | None
    last_ts: str | None
    path: Path | None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and self.rows > 0


def _parse_period_days(period: str) -> int | None:
    """Return the day count for a period string like ``5d`` or ``1mo``."""
    period = period.strip().lower()
    try:
        if period.endswith("d"):
            return int(period[:-1])
        if period.endswith("mo"):
            return int(period[:-2]) * 30
        if period.endswith("y"):
            return int(period[:-1]) * 365
    except ValueError:
        return None
    return None


def fetch_symbol(
    symbol: str,
    *,
    interval: str,
    period: str,
    out_dir: Path,
) -> FetchResult:
    """Download one symbol's bars and write them as a normalized CSV.

    The output schema is fixed and minimal — ``event_ts,open,high,low,close,
    volume`` — with ``event_ts`` as a timezone-aware UTC ISO-8601 string. Yahoo
    returns exchange-local tz-aware timestamps; they are converted to UTC here
    so no downstream stage has to guess a timezone.

    Note there is no bid/ask column: Yahoo publishes no order book, and
    fabricating a spread is exactly the defect recorded as M-1 in docs/MOCKS.md.
    """
    import yfinance as yf

    try:
        frame = yf.Ticker(symbol).history(
            period=period, interval=interval, auto_adjust=False
        )
    except Exception as exc:  # noqa: BLE001 - surface any vendor error verbatim
        return FetchResult(symbol, 0, None, None, None, error=str(exc))

    if frame is None or frame.empty:
        return FetchResult(
            symbol, 0, None, None, None, error="no rows returned by Yahoo Finance"
        )

    frame = frame.reset_index()

    # Yahoo names the index column differently for daily vs intraday intervals.
    ts_col = next(
        (c for c in ("Datetime", "Date", "index") if c in frame.columns), None
    )
    if ts_col is None:
        return FetchResult(
            symbol, 0, None, None, None,
            error=f"no timestamp column in {list(frame.columns)}",
        )

    import pandas as pd

    ts = pd.to_datetime(frame[ts_col], utc=True)

    out = pd.DataFrame(
        {
            "event_ts": ts.dt.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "open": frame["Open"].astype(float),
            "high": frame["High"].astype(float),
            "low": frame["Low"].astype(float),
            "close": frame["Close"].astype(float),
            "volume": frame["Volume"].astype(float),
        }
    )

    # Drop rows Yahoo pads with NaN around session boundaries; a bar with no
    # price is not a bar, and MarketTick would reject it downstream anyway.
    before = len(out)
    out = out.dropna(subset=["open", "high", "low", "close"])
    dropped = before - len(out)

    if out.empty:
        return FetchResult(
            symbol, 0, None, None, None, error="all rows had null prices"
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{symbol.upper()}.csv"
    out.to_csv(path, index=False)

    if dropped:
        print(f"  {symbol}: dropped {dropped} null-price row(s)", file=sys.stderr)

    return FetchResult(
        symbol=symbol,
        rows=len(out),
        first_ts=str(out["event_ts"].iloc[0]),
        last_ts=str(out["event_ts"].iloc[-1]),
        path=path,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Fetch OHLCV history into timestamped CSVs for replay."
    )
    parser.add_argument(
        "--symbols",
        required=True,
        help="Comma-separated tickers, e.g. AAPL,MSFT,NVDA",
    )
    parser.add_argument("--interval", default="1m", help="Bar interval (default: 1m).")
    parser.add_argument("--period", default="5d", help="Lookback period (default: 5d).")
    parser.add_argument(
        "--out", type=Path, default=DEFAULT_OUT, help=f"Output dir (default: {DEFAULT_OUT})"
    )
    args = parser.parse_args(argv)

    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    if not symbols:
        parser.error("--symbols produced an empty list")

    limit = MAX_PERIOD_DAYS.get(args.interval)
    requested = _parse_period_days(args.period)
    if limit and requested and requested > limit:
        print(
            f"WARNING: Yahoo retains only ~{limit}d of {args.interval} bars; "
            f"you asked for {args.period}. Expect fewer rows than requested.",
            file=sys.stderr,
        )

    print(f"Fetching {len(symbols)} symbol(s) at {args.interval} over {args.period}...")

    results = [
        fetch_symbol(s, interval=args.interval, period=args.period, out_dir=args.out)
        for s in symbols
    ]

    ok = [r for r in results if r.ok]
    bad = [r for r in results if not r.ok]

    print(f"\n{'symbol':<10} {'rows':>7}  {'first':<26} {'last':<26}")
    print("-" * 72)
    for r in sorted(ok, key=lambda r: r.symbol):
        print(f"{r.symbol:<10} {r.rows:>7}  {r.first_ts:<26} {r.last_ts:<26}")

    if bad:
        print(f"\n{len(bad)} symbol(s) failed:", file=sys.stderr)
        for r in bad:
            print(f"  {r.symbol}: {r.error}", file=sys.stderr)

    total = sum(r.rows for r in ok)
    print(f"\nWrote {total:,} bars across {len(ok)} file(s) to {args.out}/")

    # Non-zero exit when nothing was fetched, so CI and Make fail loudly rather
    # than proceeding to replay an empty directory.
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
