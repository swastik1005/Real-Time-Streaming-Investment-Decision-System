"""Live market-data producer: stream trades, build bars, publish to the bus.

The live counterpart to ``services.ingest.replay``. Both publish identical
``MarketTick`` bars to the same topic, so the pipeline, the API and the
dashboard cannot tell them apart — which is the point of the source port.

    python -m services.ingest.live --symbols AAPL,MSFT --bar-seconds 30
    python -m services.ingest.live --symbols BTC-USD,ETH-USD --duration 60

Runs until interrupted, or for ``--duration`` seconds.

**Closed markets are waited through, not treated as failure.** An equity feed
outside the session is correctly silent. The producer stays connected, reports
the session state and the next open, and publishes nothing — rather than
exiting, erroring, or inventing quotes.
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
import time
from datetime import datetime

from packages.schemas.events import DataSource
from packages.schemas.provenance import utcnow
from services.ingest.bar_builder import BarBuilder
from services.ingest.market_hours import describe_session, is_always_open
from services.ingest.sources.factory import build_source
from services.ports.market_source import SessionState, SourceKind

_LOG = logging.getLogger("live")

# How often to close bars whose interval has elapsed. Well under a bar so a
# completed bar is published promptly rather than waiting on the next trade.
FLUSH_INTERVAL_S = 1.0
STATUS_EVERY_S = 30.0


class LiveProducer:
    """Streams trades from a source, aggregates to bars, publishes to the bus."""

    def __init__(
        self,
        source,
        bus,
        topic: str,
        *,
        bar_seconds: float = 30.0,
        dry_run: bool = False,
    ) -> None:
        self._source = source
        self._bus = bus
        self._topic = topic
        self._builder = BarBuilder(bar_seconds, source=DataSource.LIVE)
        self._dry_run = dry_run
        self._stop = threading.Event()

        self.published = 0
        self.publish_errors = 0
        self._started_at = time.monotonic()
        self._last_status = 0.0

    def _publish(self, tick) -> None:
        if self._dry_run:
            self.published += 1
            print(
                f"  {tick.symbol:9s} {tick.event_ts.strftime('%H:%M:%S')} "
                f"O={tick.open:.4f} H={tick.high:.4f} L={tick.low:.4f} "
                f"C={tick.close:.4f} V={tick.volume:,.0f}"
            )
            return
        try:
            self._bus.publish(
                self._topic, key=tick.symbol, value=tick.model_dump_json().encode()
            )
            self.published += 1
        except Exception as exc:  # noqa: BLE001
            self.publish_errors += 1
            _LOG.error("failed to publish %s: %s", tick.symbol, exc)

    def _on_trade(self, trade) -> None:
        completed = self._builder.add(trade)
        if completed is not None:
            self._publish(completed)

    def run(self, duration_s: float | None = None) -> int:
        """Stream until stopped or ``duration_s`` elapses. Returns bars published."""
        self._source.start(self._on_trade)
        deadline = time.monotonic() + duration_s if duration_s else None

        try:
            while not self._stop.is_set():
                if deadline and time.monotonic() >= deadline:
                    break

                # Close bars on the clock, not on the next trade.
                for tick in self._builder.flush_due():
                    self._publish(tick)

                self._maybe_log_status()
                if self._stop.wait(FLUSH_INTERVAL_S):
                    break
        finally:
            self._source.stop()
            # Publish partial bars so the tail of a session is not discarded.
            for tick in self._builder.flush_all():
                self._publish(tick)

        return self.published

    def _maybe_log_status(self) -> None:
        now = time.monotonic()
        if now - self._last_status < STATUS_EVERY_S:
            return
        self._last_status = now

        status = self._source.status()
        elapsed = now - self._started_at
        rate = self.published / elapsed if elapsed > 0 else 0.0

        if status.trades_received == 0 and status.session in (
            SessionState.CLOSED,
            SessionState.PRE_MARKET,
        ):
            # Silence with a reason, so it cannot be mistaken for a dead feed.
            _LOG.info(
                "no trades yet — %s. Connection is %s; waiting.",
                status.detail, status.connection.value,
            )
        else:
            _LOG.info(
                "%s | trades=%d bars=%d published=%d (%.2f/s) reconnects=%d",
                status.connection.value, status.trades_received,
                self._builder.bars_emitted, self.published, rate, status.reconnects,
            )

    def stop(self) -> None:
        self._stop.set()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stream live market data to the bus.")
    parser.add_argument("--symbols", required=True, help="Comma-separated tickers.")
    parser.add_argument(
        "--source", default=None,
        help="yahoo_ws | finnhub_ws | alpaca_ws. Defaults to MARKET_SOURCE.",
    )
    parser.add_argument(
        "--bar-seconds", type=float, default=None,
        help="Bar interval. Defaults to BAR_SECONDS (30).",
    )
    parser.add_argument("--duration", type=float, default=None, help="Stop after N seconds.")
    parser.add_argument(
        "--dry-run", action="store_true", help="Print bars instead of publishing."
    )
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument(
        "--no-fallback", action="store_true",
        help="Fail instead of falling back to CSV replay.",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s | %(message)s"
    )

    from services.config import get_settings

    settings = get_settings()
    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    if not symbols:
        parser.error("--symbols produced an empty list")

    kind = SourceKind(args.source) if args.source else settings.market_source
    bar_seconds = args.bar_seconds or settings.bar_seconds

    session = describe_session(utcnow(), symbols)
    equities = [s for s in symbols if not is_always_open(s)]

    print("=" * 72)
    print("  LIVE MARKET DATA")
    print("=" * 72)
    print(f"  source     : {kind.value}")
    print(f"  symbols    : {', '.join(symbols)}")
    print(f"  bar size   : {bar_seconds:.0f}s")
    print(f"  session    : {session.message}")
    if equities and session.state is not SessionState.OPEN:
        print()
        print(f"  NOTE: {len(equities)} equity symbol(s) will be SILENT until the")
        print("        session opens. This is correct, not a fault. Crypto")
        print("        symbols (BTC-USD, ETH-USD) trade continuously if you")
        print("        want a live feed right now.")
    print("=" * 72)
    print()

    source = build_source(
        kind, symbols, settings=settings,
        allow_fallback=not args.no_fallback, verbose=args.verbose,
    )
    if source is None:
        print(
            "ERROR: no live source available. Use CSV replay instead:\n"
            "  python -m services.ingest.replay --symbols "
            f"{args.symbols} --speed 60",
            file=sys.stderr,
        )
        return 2

    bus = None
    if not args.dry_run:
        from services.config import build_event_bus

        bus = build_event_bus(settings)
        bus.create_topic(settings.topic_ticks, partitions=settings.bus_partitions)

    producer = LiveProducer(
        source, bus, settings.topic_ticks,
        bar_seconds=bar_seconds, dry_run=args.dry_run,
    )

    def handle_signal(*_args):
        print("\nstopping…")
        producer.stop()

    signal.signal(signal.SIGINT, handle_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, handle_signal)

    published = producer.run(duration_s=args.duration)

    status = source.status()
    stats = producer._builder.stats()
    print()
    print("=" * 72)
    print(f"  published        : {published:,} bar(s)")
    print(f"  trades received  : {status.trades_received:,}")
    print(f"  out-of-order     : {stats['out_of_order_trades']:,}")
    print(f"  reconnects       : {status.reconnects}")
    print(f"  publish errors   : {producer.publish_errors}")
    print(f"  final status     : {status.describe()}")
    if published == 0:
        print()
        print("  No bars published. If the market is closed this is expected —")
        print("  try --symbols BTC-USD,ETH-USD for a feed that runs continuously.")
    print("=" * 72)

    if bus is not None:
        bus.close()

    # Non-zero only on a real fault: publishing nothing because the venue is
    # shut is a correct outcome, not a failure.
    return 1 if producer.publish_errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
