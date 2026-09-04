"""Aggregate trade prints into OHLC bars.

Live feeds stream trades; the indicator engine consumes bars. This is the piece
between them, and it is where the honesty of every range-based statistic is
decided.

The alternative — stamping a vendor's session ``day_high``/``day_low`` onto
each tick — would give every event of the day an identical "range", making ATR,
Parkinson and Garman–Klass read a constant that has nothing to do with the bar.
Building real bars from real trades keeps those estimators meaningful.

**A bar closes on time, not on the next trade.** A naive builder emits a bar
only when a trade arrives after the boundary, so an illiquid symbol's 14:00 bar
might not appear until 14:07. Every downstream latency measurement would then
include the gap between trades. :meth:`BarBuilder.flush_due` closes bars by
wall clock instead, and the producer calls it on a timer.

**Empty intervals produce no bar.** A symbol with no trades in a window did not
trade; emitting a flat synthetic bar at the last price would invent volume-zero
data that the indicators cannot distinguish from a real quiet print.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from packages.schemas.events import DataSource, MarketTick
from packages.schemas.provenance import utcnow
from services.ports.market_source import Trade

_LOG = logging.getLogger("bars")

DEFAULT_BAR_SECONDS = 5.0


def floor_to_interval(ts: datetime, seconds: float) -> datetime:
    """Round a timestamp down to the start of its bar interval.

    Bars align to the epoch, so every producer and every restart agrees on
    boundaries. Aligning to process start instead would make two producers of
    the same symbol emit interleaved, non-comparable bars.
    """
    epoch_s = ts.timestamp()
    return datetime.fromtimestamp(epoch_s - (epoch_s % seconds), tz=timezone.utc)


@dataclass(slots=True)
class _OpenBar:
    """A bar still accumulating trades."""

    symbol: str
    start: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0
    trades: int = 0
    first_ingest_ts: datetime | None = None

    def add(self, trade: Trade) -> None:
        self.high = max(self.high, trade.price)
        self.low = min(self.low, trade.price)
        self.close = trade.price
        self.volume += trade.size
        self.trades += 1

    def to_tick(self, source: DataSource) -> MarketTick:
        return MarketTick.from_bar(
            source=source,
            symbol=self.symbol,
            # The bar's event time is its interval start, so bars from
            # different symbols in the same interval share a timestamp and the
            # pipeline's windowing lines them up.
            event_ts=self.start,
            open=self.open,
            high=self.high,
            low=self.low,
            close=self.close,
            volume=self.volume,
            # Preserve when the *first* trade of the bar reached us: it is the
            # honest arrival time for latency, and it is what makes
            # process_ts - ingest_ts a real transport measurement rather than
            # a measure of how long the bar happened to stay open.
            ingest_ts=self.first_ingest_ts or utcnow(),
        )


class BarBuilder:
    """Turns trades into bars, one open bar per symbol.

    Thread-safe: the websocket callback adds trades from the reader thread
    while the producer flushes from a timer thread.
    """

    def __init__(
        self,
        bar_seconds: float = DEFAULT_BAR_SECONDS,
        *,
        source: DataSource = DataSource.LIVE,
    ) -> None:
        if bar_seconds <= 0:
            raise ValueError(f"bar_seconds must be > 0, got {bar_seconds}")
        self._bar_seconds = bar_seconds
        self._source = source
        self._open: dict[str, _OpenBar] = {}
        # Last interval already emitted per symbol. Without this, a trade
        # arriving after flush_due() closed its interval starts a *second* bar
        # with the same start time, and the same (symbol, interval) is emitted
        # twice. Downstream that produces two bars sharing one deterministic
        # event_id, so the pipeline's idempotency check silently drops one --
        # losing whichever half of the interval lost the race.
        self._last_flushed: dict[str, datetime] = {}
        self._lock = threading.Lock()
        self.trades_seen = 0
        self.bars_emitted = 0
        self.out_of_order_trades = 0

    @property
    def bar_seconds(self) -> float:
        return self._bar_seconds

    def add(self, trade: Trade) -> MarketTick | None:
        """Add a trade. Returns a completed bar if this trade started a new one."""
        start = floor_to_interval(trade.event_ts, self._bar_seconds)

        with self._lock:
            self.trades_seen += 1

            last = self._last_flushed.get(trade.symbol)
            if last is not None and start <= last:
                # Its interval is already closed and published.
                self.out_of_order_trades += 1
                _LOG.debug(
                    "trade for %s at %s belongs to interval %s, already emitted",
                    trade.symbol, trade.event_ts.isoformat(), start.isoformat(),
                )
                return None

            current = self._open.get(trade.symbol)

            if current is None:
                self._open[trade.symbol] = self._new_bar(trade, start)
                return None

            if start == current.start:
                current.add(trade)
                return None

            if start < current.start:
                # A late trade belonging to a bar already closed. Counted, not
                # silently folded into the current bar, which would attribute
                # its price to the wrong interval.
                self.out_of_order_trades += 1
                _LOG.debug(
                    "late trade for %s: %s belongs to bar %s, current bar is %s",
                    trade.symbol, trade.event_ts.isoformat(),
                    start.isoformat(), current.start.isoformat(),
                )
                return None

            finished = current
            self._open[trade.symbol] = self._new_bar(trade, start)
            self._last_flushed[trade.symbol] = finished.start
            self.bars_emitted += 1

        return finished.to_tick(self._source)

    def _new_bar(self, trade: Trade, start: datetime) -> _OpenBar:
        return _OpenBar(
            symbol=trade.symbol,
            start=start,
            open=trade.price,
            high=trade.price,
            low=trade.price,
            close=trade.price,
            volume=trade.size,
            trades=1,
            first_ingest_ts=trade.ingest_ts,
        )

    def flush_due(self, now: datetime | None = None) -> list[MarketTick]:
        """Close every bar whose interval has elapsed.

        Called on a timer so bars appear on schedule rather than waiting for
        the next trade. Without this an illiquid symbol's bar is delayed by the
        gap between its trades, and every downstream latency figure inherits
        that delay.
        """
        now = now or utcnow()
        cutoff = floor_to_interval(now, self._bar_seconds)
        out: list[MarketTick] = []

        with self._lock:
            for symbol, bar in list(self._open.items()):
                if bar.start < cutoff:
                    out.append(bar.to_tick(self._source))
                    del self._open[symbol]
                    self._last_flushed[symbol] = bar.start
                    self.bars_emitted += 1
        return out

    def flush_all(self) -> list[MarketTick]:
        """Close every open bar. For shutdown, so partial bars are not lost."""
        with self._lock:
            out = [bar.to_tick(self._source) for bar in self._open.values()]
            for symbol, bar in self._open.items():
                self._last_flushed[symbol] = bar.start
            self.bars_emitted += len(out)
            self._open.clear()
        return out

    @property
    def open_symbols(self) -> list[str]:
        with self._lock:
            return sorted(self._open)

    def stats(self) -> dict[str, int | float]:
        return {
            "bar_seconds": self._bar_seconds,
            "trades_seen": self.trades_seen,
            "bars_emitted": self.bars_emitted,
            "out_of_order_trades": self.out_of_order_trades,
            "open_bars": len(self._open),
        }
