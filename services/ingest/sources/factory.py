"""Select a market source, with CSV replay as the fallback.

The single selection point for market data, matching how every other port in
this system is chosen. ``MARKET_SOURCE`` picks the provider; a live provider
that cannot start falls back to replay **loudly** — the fallback is logged,
reported in ``SourceStatus.detail``, and shown on the dashboard, because a
system silently replaying yesterday's CSVs while claiming to be live is the
worst failure this codebase can have.
"""

from __future__ import annotations

import logging
from pathlib import Path

from services.ports.market_source import SourceKind

_LOG = logging.getLogger("source.factory")


class SourceUnavailable(RuntimeError):
    """A live source could not start and no fallback was permitted."""


def build_source(
    kind: SourceKind | str,
    symbols: list[str],
    *,
    settings=None,
    allow_fallback: bool = True,
    verbose: bool = False,
):
    """Build the configured source.

    Args:
        kind: Which provider to use.
        symbols: Symbols to subscribe to.
        settings: Resolved ``Settings``; loaded from the environment if omitted.
        allow_fallback: When a live provider cannot be constructed (missing
            key, unavailable dependency), fall back to CSV replay rather than
            raising. The fallback is always announced.
        verbose: Log the first few trades, for eyeballing a new feed.

    Returns:
        A live source exposing ``start(on_trade)`` / ``stop()``, or ``None``
        when the caller should use CSV replay. Returning ``None`` rather than a
        fake live source keeps the replay path visibly distinct.

    Raises:
        SourceUnavailable: if the live provider cannot start and
            ``allow_fallback`` is False.
    """
    if settings is None:
        from services.config import get_settings

        settings = get_settings()

    kind = SourceKind(kind) if not isinstance(kind, SourceKind) else kind

    if kind is SourceKind.REPLAY:
        return None

    try:
        if kind is SourceKind.YAHOO_WS:
            from services.ingest.sources.yahoo_ws import YahooWebSocketSource

            return YahooWebSocketSource(symbols, verbose=verbose)

        if kind is SourceKind.FINNHUB_WS:
            from services.ingest.sources.ws_base import FinnhubSource

            return FinnhubSource(symbols, settings.finnhub_api_key or "", verbose=verbose)

        if kind is SourceKind.ALPACA_WS:
            from services.ingest.sources.ws_base import AlpacaSource

            return AlpacaSource(
                symbols,
                settings.alpaca_api_key or "",
                secret_key=settings.alpaca_secret_key or "",
                verbose=verbose,
            )

    except Exception as exc:  # noqa: BLE001
        message = f"{kind.value} unavailable: {exc}"
        if not allow_fallback:
            raise SourceUnavailable(message) from exc

        # Loud, not silent. A system quietly replaying CSVs while presenting
        # itself as live is indistinguishable from a working one at a glance.
        _LOG.warning("=" * 70)
        _LOG.warning("LIVE SOURCE UNAVAILABLE - FALLING BACK TO CSV REPLAY")
        _LOG.warning("  %s", message)
        _LOG.warning("  Data will be REPLAYED HISTORY, not live market data.")
        _LOG.warning("  The dashboard shows REPLAY in the status bar.")
        _LOG.warning("=" * 70)
        return None

    raise SourceUnavailable(f"unknown market source: {kind}")


def replay_available(data_dir: Path) -> tuple[bool, str]:
    """Whether CSV replay can run, and why not if it cannot."""
    if not data_dir.is_dir():
        return False, f"no replay directory at {data_dir}"
    csvs = list(data_dir.glob("*.csv"))
    if not csvs:
        return False, (
            f"no CSVs in {data_dir}; run "
            f"python -m services.ingest.fetch_history --symbols AAPL,MSFT"
        )
    return True, f"{len(csvs)} symbol file(s) in {data_dir}"
