"""The MarketSource port: where ticks come from.

One interface over CSV replay and every live vendor, so the producer, the
pipeline and the dashboard never learn which is behind it. Swapping providers
is a config change; falling back to replay is a config change.

**Trades are not bars.** Every live vendor here streams *trade prints* — a
price and a size at an instant — while the indicator engine consumes OHLC
bars. A trade has no intrabar range, so mapping a vendor's session
``day_high``/``day_low`` onto a tick's high/low would stamp the same range on
every event of the day and quietly corrupt ATR, Parkinson and Garman-Klass.
Sources therefore emit :class:`Trade`, and ``services.ingest.bar_builder``
aggregates trades into real bars. The CSV replay source already has bars and
emits them directly.

**Market hours are a first-class state, not an error.** A live equity source
outside the regular session is *correctly* silent, and that is different from a
dead connection. :class:`SourceStatus` distinguishes them so the dashboard can
say "market closed, next open 13:30 UTC" instead of showing a stale board that
looks broken.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Iterator, Protocol, runtime_checkable

from packages.schemas.events import MarketTick


class SourceKind(StrEnum):
    """Which implementation is behind the port. Reported on /health."""

    REPLAY = "replay"
    YAHOO_WS = "yahoo_ws"
    FINNHUB_WS = "finnhub_ws"
    ALPACA_WS = "alpaca_ws"


class SessionState(StrEnum):
    """Where the venue is in its trading day.

    ``CLOSED`` is a normal operating state for an equity feed, not a fault. The
    producer keeps the connection and waits; the dashboard says so rather than
    implying the pipeline broke.
    """

    OPEN = "open"
    PRE_MARKET = "pre_market"
    AFTER_HOURS = "after_hours"
    CLOSED = "closed"
    ALWAYS_OPEN = "always_open"  # crypto and FX


class ConnectionState(StrEnum):
    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    RECONNECTING = "reconnecting"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class Trade:
    """One trade print from a live feed.

    Deliberately *not* a :class:`MarketTick`: a tick in this system is a bar
    with OHLC, and a single trade has none. Keeping the two types distinct is
    what stops a vendor's day-level aggregates being passed off as intrabar
    range.
    """

    symbol: str
    price: float
    size: float
    event_ts: datetime
    ingest_ts: datetime
    exchange: str | None = None
    conditions: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.price <= 0:
            raise ValueError(f"trade price must be > 0, got {self.price}")
        if self.size < 0:
            raise ValueError(f"trade size must be >= 0, got {self.size}")
        if self.event_ts.tzinfo is None or self.ingest_ts.tzinfo is None:
            raise ValueError("trade timestamps must be timezone-aware")

    @property
    def latency_ms(self) -> float:
        """Venue timestamp to our receipt. Real transport latency."""
        return (self.ingest_ts - self.event_ts).total_seconds() * 1000.0


@dataclass(slots=True)
class SourceStatus:
    """What the source is doing right now, for /health and the dashboard."""

    kind: SourceKind
    connection: ConnectionState
    session: SessionState
    symbols: list[str] = field(default_factory=list)
    detail: str = ""
    trades_received: int = 0
    bars_emitted: int = 0
    reconnects: int = 0
    last_trade_at: datetime | None = None
    next_open: datetime | None = None
    error: str | None = None

    @property
    def is_live(self) -> bool:
        return self.kind is not SourceKind.REPLAY

    @property
    def is_healthy(self) -> bool:
        """Connected, and either receiving or legitimately quiet.

        A closed market with a live connection is healthy. A disconnected
        socket during an open session is not. Collapsing those two into one
        boolean is how a broken feed gets mistaken for a quiet one.
        """
        if self.connection is not ConnectionState.CONNECTED:
            return False
        if self.session in (SessionState.CLOSED, SessionState.PRE_MARKET):
            return True
        return self.error is None

    def describe(self) -> str:
        bits = [f"{self.kind.value}", f"{self.connection.value}", f"session={self.session.value}"]
        if self.symbols:
            bits.append(f"{len(self.symbols)} symbol(s)")
        if self.reconnects:
            bits.append(f"{self.reconnects} reconnect(s)")
        if self.error:
            bits.append(f"error={self.error[:80]}")
        return " · ".join(bits)


@runtime_checkable
class MarketSource(Protocol):
    """A source of market data, live or replayed."""

    @property
    def kind(self) -> SourceKind: ...

    def status(self) -> SourceStatus:
        """Current connection and session state. Never raises."""
        ...

    def stream(self) -> Iterator[MarketTick]:
        """Yield bars until stopped.

        Live sources yield only completed bars, so a consumer cannot tell a
        replayed bar from a live one — which is the point of the port.
        Blocks while the market is closed rather than raising or ending.
        """
        ...

    def stop(self) -> None:
        """Ask the stream to finish. Idempotent and safe from another thread."""
        ...
