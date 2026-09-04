"""Yahoo Finance WebSocket source. No API key required.

The default live provider, chosen because it is the only one of the three that
works with nothing configured — which keeps `make dev` a single command on a
clean clone.

Verified live on 2026-08-29 (Saturday, US market closed): the socket connects,
subscribes, and delivers BTC-USD/ETH-USD trades continuously while AAPL and
MSFT stay silent. That is the correct behaviour for a closed equity session and
is exactly why :mod:`services.ingest.market_hours` exists — silence has to be
attributable.

Message shape observed on the wire::

    {"id": "ETH-USD", "price": 2440.6, "time": "1787979412000",
     "exchange": "CCC", "market_hours": 1, "day_volume": "15271286784",
     "day_high": 2445.976, "day_low": 2435.1348, "open_price": 2442.7463, ...}

``day_high``/``day_low``/``open_price`` are **session** aggregates. They are
deliberately not mapped onto a tick's OHLC — see
:mod:`services.ingest.bar_builder` for why that would corrupt every range-based
volatility estimator. Only ``price`` and ``time`` are taken.

``last_size`` on crypto messages mirrors ``day_volume`` (a running 24h total),
not the size of this trade, so it is not usable as trade size. Volume is
therefore derived from the *change* in ``day_volume`` between messages, and
reported as 0 when that is unavailable rather than invented.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone

from packages.schemas.provenance import utcnow
from services.ports.market_source import (
    ConnectionState,
    SessionState,
    SourceKind,
    SourceStatus,
    Trade,
)

_LOG = logging.getLogger("source.yahoo")

# Yahoo's stream sends nothing at all when every subscribed symbol is idle, so
# a silent socket is not evidence of a dead one. Only reconnect after a long
# gap, and only when the session says trades were expected.
IDLE_RECONNECT_S = 300.0


class YahooWebSocketSource:
    """Streams trades from Yahoo's public websocket via ``yfinance``."""

    kind = SourceKind.YAHOO_WS

    def __init__(self, symbols: list[str], *, verbose: bool = False) -> None:
        if not symbols:
            raise ValueError("at least one symbol is required")
        self._symbols = [s.strip().upper() for s in symbols if s.strip()]
        self._verbose = verbose

        self._ws = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._on_trade = None

        self._lock = threading.Lock()
        self._connection = ConnectionState.DISCONNECTED
        self._trades = 0
        self._reconnects = 0
        self._last_trade_at: datetime | None = None
        self._error: str | None = None
        # Running day_volume per symbol, so trade size can be derived from its
        # delta rather than fabricated.
        self._last_day_volume: dict[str, float] = {}

    # ------------------------------------------------------------------ #

    @property
    def symbols(self) -> list[str]:
        return list(self._symbols)

    def status(self) -> SourceStatus:
        from services.ingest.market_hours import describe_session

        info = describe_session(utcnow(), self._symbols)
        with self._lock:
            return SourceStatus(
                kind=self.kind,
                connection=self._connection,
                session=info.state,
                symbols=list(self._symbols),
                detail=info.message,
                trades_received=self._trades,
                reconnects=self._reconnects,
                last_trade_at=self._last_trade_at,
                next_open=info.next_open_utc,
                error=self._error,
            )

    # ------------------------------------------------------------------ #

    def _parse(self, message: dict) -> Trade | None:
        """Turn one wire message into a Trade, or None if unusable."""
        symbol = message.get("id")
        price = message.get("price")
        if not symbol or price is None:
            return None

        try:
            price = float(price)
        except (TypeError, ValueError):
            return None
        if price <= 0:
            return None

        raw_time = message.get("time")
        if raw_time is not None:
            try:
                event_ts = datetime.fromtimestamp(int(raw_time) / 1000.0, tz=timezone.utc)
            except (TypeError, ValueError, OSError):
                event_ts = utcnow()
        else:
            event_ts = utcnow()

        # Derive size from the change in cumulative day volume. Yahoo's
        # last_size is a running total on crypto, so using it directly would
        # report billions of shares per trade.
        size = 0.0
        raw_volume = message.get("day_volume")
        if raw_volume is not None:
            try:
                total = float(raw_volume)
                previous = self._last_day_volume.get(symbol)
                if previous is not None and total >= previous:
                    size = total - previous
                self._last_day_volume[symbol] = total
            except (TypeError, ValueError):
                pass

        return Trade(
            symbol=str(symbol).upper(),
            price=price,
            size=size,
            event_ts=event_ts,
            ingest_ts=utcnow(),
            exchange=message.get("exchange"),
        )

    def _handle(self, message: dict) -> None:
        if self._stop.is_set():
            return
        try:
            trade = self._parse(message)
        except Exception as exc:  # noqa: BLE001 - one bad message must not kill the feed
            _LOG.warning("could not parse message: %s", exc)
            return

        if trade is None:
            return

        with self._lock:
            self._trades += 1
            self._last_trade_at = trade.ingest_ts
            self._error = None

        if self._verbose and self._trades <= 5:
            _LOG.info(
                "trade %s @ %.4f (venue latency %.0f ms)",
                trade.symbol, trade.price, trade.latency_ms,
            )
        if self._on_trade is not None:
            self._on_trade(trade)

    # ------------------------------------------------------------------ #

    def start(self, on_trade) -> None:
        """Connect and stream trades to ``on_trade`` on a background thread."""
        self._on_trade = on_trade
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run_with_reconnect, name="yahoo-ws", daemon=True
        )
        self._thread.start()

    def _run_with_reconnect(self) -> None:
        """Connect, and keep reconnecting with capped exponential backoff."""
        backoff = 1.0
        max_backoff = 60.0

        while not self._stop.is_set():
            try:
                with self._lock:
                    self._connection = ConnectionState.CONNECTING

                import yfinance as yf

                self._ws = yf.WebSocket()
                self._ws.subscribe(self._symbols)

                with self._lock:
                    self._connection = ConnectionState.CONNECTED
                    self._error = None
                backoff = 1.0  # a successful connect resets the backoff
                _LOG.info(
                    "connected to Yahoo websocket, subscribed to %d symbol(s)",
                    len(self._symbols),
                )

                # Blocks until the socket drops or stop() closes it.
                self._ws.listen(self._handle)

            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    self._error = f"{type(exc).__name__}: {exc}"[:200]
                _LOG.warning("Yahoo websocket error: %s", self._error)

            if self._stop.is_set():
                break

            with self._lock:
                self._connection = ConnectionState.RECONNECTING
                self._reconnects += 1
            _LOG.info("reconnecting to Yahoo in %.0fs (attempt %d)", backoff, self._reconnects)

            # Wait on the stop event rather than sleeping, so shutdown during a
            # 60-second backoff is immediate instead of hanging the process.
            if self._stop.wait(backoff):
                break
            backoff = min(backoff * 2, max_backoff)

        with self._lock:
            self._connection = ConnectionState.DISCONNECTED
        _LOG.info("Yahoo websocket stopped")

    def stop(self) -> None:
        # yfinance logs the close handshake as an ERROR with a traceback. On an
        # intentional stop that is expected, and printing it makes a clean
        # shutdown look like a crash.
        logging.getLogger("yfinance").setLevel(logging.CRITICAL)
        self._stop.set()
        if self._ws is not None:
            try:
                self._ws.close()
            except Exception:  # noqa: BLE001 - already closing
                pass
        if self._thread is not None:
            self._thread.join(timeout=5)
