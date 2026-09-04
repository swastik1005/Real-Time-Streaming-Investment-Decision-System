"""Shared websocket plumbing for the keyed providers.

Finnhub and Alpaca differ only in URL, handshake and message shape, so the
connection lifecycle — connect, authenticate, subscribe, read, reconnect with
capped exponential backoff — lives here once.

**Reconnect backoff is capped and jittered.** Uncapped doubling reaches hours;
unjittered backoff makes every client of a vendor that just restarted reconnect
in lockstep and reproduce the thundering herd that took it down.

**Backoff resets only after a connection proves itself.** Resetting on connect
alone turns a server that accepts and immediately drops into a hot reconnect
loop at the minimum interval. A connection has to survive
``STABLE_AFTER_S`` before its backoff is forgiven.

**Rate limits are respected on subscribe, not just on connect.** Both vendors
cap symbols per connection and messages per second on the free tier; batching
subscriptions with a small delay avoids tripping either.
"""

from __future__ import annotations

import json
import logging
import random
import threading
import time
from abc import ABC, abstractmethod
from datetime import datetime, timezone

from packages.schemas.provenance import utcnow
from services.ports.market_source import (
    ConnectionState,
    SourceKind,
    SourceStatus,
    Trade,
)

_LOG = logging.getLogger("source.ws")

INITIAL_BACKOFF_S = 1.0
MAX_BACKOFF_S = 60.0
# A connection alive this long is considered good, so its backoff resets.
STABLE_AFTER_S = 30.0
# Pause between subscribe batches, to stay under per-second message caps.
SUBSCRIBE_BATCH = 20
SUBSCRIBE_PAUSE_S = 0.25


class WebSocketSource(ABC):
    """Base for keyed websocket providers."""

    kind: SourceKind = SourceKind.FINNHUB_WS

    def __init__(self, symbols: list[str], api_key: str, *, verbose: bool = False) -> None:
        if not symbols:
            raise ValueError("at least one symbol is required")
        if not api_key:
            raise ValueError(
                f"{self.kind.value} requires an API key. See docs/RUNBOOK.md "
                f"section 4c, or use MARKET_SOURCE=yahoo_ws which needs none."
            )
        self._symbols = [s.strip().upper() for s in symbols if s.strip()]
        self._api_key = api_key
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

    # -- provider-specific ------------------------------------------------ #

    @property
    @abstractmethod
    def url(self) -> str:
        """Websocket endpoint, including any key in the query string."""

    def auth_messages(self) -> list[dict]:
        """Frames to send before subscribing. Empty when the key is in the URL."""
        return []

    @abstractmethod
    def subscribe_messages(self, symbols: list[str]) -> list[dict]:
        """Frames that subscribe to a batch of symbols."""

    @abstractmethod
    def parse(self, payload: dict) -> list[Trade]:
        """Extract trades from one wire message. Return [] for control frames."""

    # -- lifecycle -------------------------------------------------------- #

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

    def start(self, on_trade) -> None:
        self._on_trade = on_trade
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run_with_reconnect, name=f"{self.kind.value}-ws", daemon=True
        )
        self._thread.start()

    def _run_with_reconnect(self) -> None:
        backoff = INITIAL_BACKOFF_S

        while not self._stop.is_set():
            connected_at = None
            try:
                with self._lock:
                    self._connection = ConnectionState.CONNECTING

                from websockets.sync.client import connect

                with connect(self.url, open_timeout=15, close_timeout=5) as ws:
                    self._ws = ws
                    connected_at = time.monotonic()

                    for message in self.auth_messages():
                        ws.send(json.dumps(message))

                    # Batch subscriptions to stay under per-second caps.
                    for i in range(0, len(self._symbols), SUBSCRIBE_BATCH):
                        batch = self._symbols[i : i + SUBSCRIBE_BATCH]
                        for message in self.subscribe_messages(batch):
                            ws.send(json.dumps(message))
                        if i + SUBSCRIBE_BATCH < len(self._symbols):
                            time.sleep(SUBSCRIBE_PAUSE_S)

                    with self._lock:
                        self._connection = ConnectionState.CONNECTED
                        self._error = None
                    _LOG.info(
                        "%s connected, subscribed to %d symbol(s)",
                        self.kind.value, len(self._symbols),
                    )

                    self._read_loop(ws)

            except Exception as exc:  # noqa: BLE001
                if self._stop.is_set():
                    break
                with self._lock:
                    self._error = f"{type(exc).__name__}: {exc}"[:200]
                _LOG.warning("%s error: %s", self.kind.value, self._error)

            if self._stop.is_set():
                break

            # Only forgive the backoff if the connection actually held. A
            # server that accepts then immediately drops must not be hammered.
            if connected_at is not None and (time.monotonic() - connected_at) >= STABLE_AFTER_S:
                backoff = INITIAL_BACKOFF_S

            with self._lock:
                self._connection = ConnectionState.RECONNECTING
                self._reconnects += 1

            wait = backoff + random.uniform(0, backoff * 0.3)
            _LOG.info(
                "%s reconnecting in %.1fs (attempt %d)",
                self.kind.value, wait, self._reconnects,
            )
            if self._stop.wait(wait):
                break
            backoff = min(backoff * 2, MAX_BACKOFF_S)

        with self._lock:
            self._connection = ConnectionState.DISCONNECTED
        _LOG.info("%s stopped", self.kind.value)

    def _read_loop(self, ws) -> None:
        while not self._stop.is_set():
            raw = ws.recv()
            if raw is None:
                return
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                _LOG.debug("%s sent non-JSON frame, ignoring", self.kind.value)
                continue

            try:
                trades = self.parse(payload)
            except Exception as exc:  # noqa: BLE001 - one bad frame must not kill the feed
                _LOG.warning("%s parse error: %s", self.kind.value, exc)
                continue

            for trade in trades:
                with self._lock:
                    self._trades += 1
                    self._last_trade_at = trade.ingest_ts
                if self._verbose and self._trades <= 5:
                    _LOG.info("trade %s @ %.4f", trade.symbol, trade.price)
                if self._on_trade is not None:
                    self._on_trade(trade)

    def stop(self) -> None:
        self._stop.set()
        if self._ws is not None:
            try:
                self._ws.close()
            except Exception:  # noqa: BLE001 - already closing
                pass
        if self._thread is not None:
            self._thread.join(timeout=5)


def _ts_from_ms(value) -> datetime:
    try:
        return datetime.fromtimestamp(int(value) / 1000.0, tz=timezone.utc)
    except (TypeError, ValueError, OSError):
        return utcnow()


class FinnhubSource(WebSocketSource):
    """Finnhub trade stream.

    Free tier: real US equity trades, roughly 50 symbols per connection.
    Sends ``{"type":"ping"}`` frames which are control, not data.

    NOT verified live — no Finnhub key was available in this environment. The
    message shape below is from Finnhub's published docs, not from the wire.
    """

    kind = SourceKind.FINNHUB_WS

    @property
    def url(self) -> str:
        return f"wss://ws.finnhub.io?token={self._api_key}"

    def subscribe_messages(self, symbols: list[str]) -> list[dict]:
        return [{"type": "subscribe", "symbol": s} for s in symbols]

    def parse(self, payload: dict) -> list[Trade]:
        if payload.get("type") != "trade":
            return []  # ping / control frames
        now = utcnow()
        out = []
        for item in payload.get("data", []):
            price = item.get("p")
            symbol = item.get("s")
            if price is None or not symbol:
                continue
            out.append(
                Trade(
                    symbol=str(symbol).upper(),
                    price=float(price),
                    size=float(item.get("v") or 0.0),
                    event_ts=_ts_from_ms(item.get("t")),
                    ingest_ts=now,
                    conditions=tuple(item.get("c") or ()),
                )
            )
        return out


class AlpacaSource(WebSocketSource):
    """Alpaca IEX trade stream.

    Free tier: IEX-only consolidated trades, which is a genuine but partial
    view of the market — IEX is a few percent of US volume, so prices are real
    trades but not every trade. That is a data-quality caveat worth stating
    rather than presenting IEX prints as full market coverage.

    Authenticates with a frame after connecting, unlike Finnhub's URL token.

    NOT verified live — no Alpaca key was available in this environment.
    """

    kind = SourceKind.ALPACA_WS

    def __init__(self, symbols: list[str], api_key: str, secret_key: str = "", **kw) -> None:
        super().__init__(symbols, api_key, **kw)
        if not secret_key:
            raise ValueError(
                "Alpaca needs both ALPACA_API_KEY and ALPACA_SECRET_KEY."
            )
        self._secret = secret_key

    @property
    def url(self) -> str:
        return "wss://stream.data.alpaca.markets/v2/iex"

    def auth_messages(self) -> list[dict]:
        return [{"action": "auth", "key": self._api_key, "secret": self._secret}]

    def subscribe_messages(self, symbols: list[str]) -> list[dict]:
        return [{"action": "subscribe", "trades": symbols}]

    def parse(self, payload: dict) -> list[Trade]:
        # Alpaca frames a list of events per message.
        events = payload if isinstance(payload, list) else [payload]
        now = utcnow()
        out = []
        for item in events:
            if not isinstance(item, dict) or item.get("T") != "t":
                continue  # 't' is a trade; others are success/subscription/error
            price, symbol = item.get("p"), item.get("S")
            if price is None or not symbol:
                continue
            raw_ts = item.get("t")
            try:
                # RFC-3339 with nanoseconds; trim to microseconds for fromisoformat.
                text = str(raw_ts).replace("Z", "+00:00")
                if "." in text:
                    head, _, tail = text.partition(".")
                    frac, sign, offset = (
                        tail.partition("+") if "+" in tail else tail.partition("-")
                    )
                    text = f"{head}.{frac[:6]}{sign}{offset}"
                event_ts = datetime.fromisoformat(text)
            except (TypeError, ValueError):
                event_ts = now
            out.append(
                Trade(
                    symbol=str(symbol).upper(),
                    price=float(price),
                    size=float(item.get("s") or 0.0),
                    event_ts=event_ts,
                    ingest_ts=now,
                    exchange=item.get("x"),
                    conditions=tuple(item.get("c") or ()),
                )
            )
        return out
