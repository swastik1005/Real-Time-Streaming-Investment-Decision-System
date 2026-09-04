"""Trade-to-bar aggregation tests.

The regression that matters most is the duplicate-interval bug, found by
running the live feed rather than by reading the code: after ``flush_due``
closed an interval, a late trade for that same interval started a *second* bar
with the same start time. Both carried the same deterministic ``event_id``, so
the pipeline's idempotency check silently dropped one — losing whichever half
of the interval lost the race.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from packages.schemas.events import DataSource
from services.ingest.bar_builder import BarBuilder, floor_to_interval
from services.ports.market_source import Trade

BASE = datetime(2026, 8, 29, 14, 0, 0, tzinfo=timezone.utc)


def trade(symbol="AAPL", price=100.0, size=10.0, offset_s=0.0) -> Trade:
    ts = BASE + timedelta(seconds=offset_s)
    return Trade(symbol=symbol, price=price, size=size, event_ts=ts, ingest_ts=ts)


class TestFloorToInterval:
    def test_aligns_to_the_epoch_not_to_process_start(self):
        """Two producers of one symbol must agree on boundaries."""
        ts = datetime(2026, 8, 29, 14, 0, 7, tzinfo=timezone.utc)
        assert floor_to_interval(ts, 5.0).second == 5
        assert floor_to_interval(ts, 15.0).second == 0
        assert floor_to_interval(ts, 30.0).second == 0

    def test_is_idempotent(self):
        ts = datetime(2026, 8, 29, 14, 3, 22, tzinfo=timezone.utc)
        once = floor_to_interval(ts, 10.0)
        assert floor_to_interval(once, 10.0) == once


class TestAccumulation:
    def test_first_trade_opens_a_bar_without_emitting(self):
        assert BarBuilder(10.0).add(trade()) is None

    def test_trades_in_one_interval_form_one_bar(self):
        b = BarBuilder(10.0)
        for price, offset in [(100.0, 0), (105.0, 2), (95.0, 4), (102.0, 6)]:
            assert b.add(trade(price=price, offset_s=offset)) is None

        bar = b.add(trade(price=110.0, offset_s=11))  # next interval closes it
        assert bar is not None
        assert bar.open == 100.0
        assert bar.high == 105.0
        assert bar.low == 95.0
        assert bar.close == 102.0
        assert bar.volume == 40.0

    def test_bar_event_ts_is_the_interval_start(self):
        """So bars for different symbols in one interval align downstream."""
        b = BarBuilder(10.0)
        b.add(trade(offset_s=3))
        bar = b.add(trade(offset_s=13))
        assert bar.event_ts == BASE

    def test_symbols_are_tracked_independently(self):
        b = BarBuilder(10.0)
        b.add(trade("AAPL", 100.0))
        b.add(trade("MSFT", 200.0))
        assert sorted(b.open_symbols) == ["AAPL", "MSFT"]

        bar = b.add(trade("AAPL", 101.0, offset_s=11))
        assert bar.symbol == "AAPL"
        assert bar.close == 100.0

    def test_bar_is_marked_as_live(self):
        b = BarBuilder(10.0, source=DataSource.LIVE)
        b.add(trade())
        assert b.add(trade(offset_s=11)).source is DataSource.LIVE

    def test_ingest_ts_is_the_first_trade_not_the_close(self):
        """Latency must measure transport, not how long the bar stayed open."""
        b = BarBuilder(10.0)
        first = trade(offset_s=0)
        b.add(first)
        b.add(trade(offset_s=5))
        bar = b.add(trade(offset_s=11))
        assert bar.ingest_ts == first.ingest_ts


class TestFlushDue:
    def test_closes_bars_on_the_clock_not_on_the_next_trade(self):
        """An illiquid symbol's bar must not wait for its next print."""
        b = BarBuilder(10.0)
        b.add(trade(offset_s=1))

        assert b.flush_due(now=BASE + timedelta(seconds=5)) == []
        bars = b.flush_due(now=BASE + timedelta(seconds=15))
        assert len(bars) == 1
        assert bars[0].event_ts == BASE

    def test_flush_all_emits_partial_bars(self):
        b = BarBuilder(60.0)
        b.add(trade("AAPL"))
        b.add(trade("MSFT", price=200.0))
        assert len(b.flush_all()) == 2
        assert b.open_symbols == []

    def test_empty_interval_produces_no_bar(self):
        """A symbol that did not trade did not trade; no synthetic flat bar."""
        b = BarBuilder(10.0)
        assert b.flush_due(now=BASE + timedelta(seconds=100)) == []
        assert b.bars_emitted == 0


class TestDuplicateIntervalRegression:
    """The bug the live feed exposed: one interval emitted twice."""

    def test_late_trade_does_not_reopen_a_flushed_interval(self):
        b = BarBuilder(10.0)
        b.add(trade(price=100.0, offset_s=1))

        flushed = b.flush_due(now=BASE + timedelta(seconds=15))
        assert len(flushed) == 1

        # A straggler for the interval just closed.
        assert b.add(trade(price=101.0, offset_s=4)) is None
        assert b.out_of_order_trades == 1

        remaining = b.flush_all()
        assert remaining == [], "a flushed interval was reopened"

    def test_no_interval_is_emitted_twice(self):
        b = BarBuilder(10.0)
        emitted: list = []

        for i in range(40):
            bar = b.add(trade(price=100.0 + i, offset_s=i * 1.5))
            if bar:
                emitted.append(bar)
            if i % 7 == 0:
                emitted.extend(b.flush_due(now=BASE + timedelta(seconds=i * 1.5)))
        emitted.extend(b.flush_all())

        keys = [(bar.symbol, bar.event_ts) for bar in emitted]
        assert len(keys) == len(set(keys)), f"duplicate intervals: {keys}"

    def test_duplicate_bars_would_collide_on_event_id(self):
        """Why the bug was silent: the ids match, so dedup hides the loss."""
        b = BarBuilder(10.0)
        b.add(trade(price=100.0, offset_s=1))
        first = b.flush_due(now=BASE + timedelta(seconds=15))[0]

        b2 = BarBuilder(10.0)
        b2.add(trade(price=999.0, offset_s=4))
        second = b2.flush_due(now=BASE + timedelta(seconds=15))[0]

        assert first.event_id == second.event_id
        assert first.close != second.close

    def test_out_of_order_trade_is_counted_not_folded_in(self):
        b = BarBuilder(10.0)
        b.add(trade(price=100.0, offset_s=1))
        b.add(trade(price=200.0, offset_s=11))     # opens interval 2
        assert b.add(trade(price=150.0, offset_s=3)) is None  # belongs to 1

        assert b.out_of_order_trades == 1
        bar = b.flush_all()[0]
        assert bar.high == 200.0, "a late trade leaked into the wrong interval"


class TestValidation:
    @pytest.mark.parametrize("seconds", [0.0, -5.0])
    def test_rejects_non_positive_interval(self, seconds):
        with pytest.raises(ValueError, match="bar_seconds"):
            BarBuilder(seconds)

    def test_rejects_non_positive_price(self):
        with pytest.raises(ValueError, match="price"):
            Trade("AAPL", 0.0, 1.0, BASE, BASE)

    def test_rejects_negative_size(self):
        with pytest.raises(ValueError, match="size"):
            Trade("AAPL", 10.0, -1.0, BASE, BASE)

    def test_rejects_naive_timestamps(self):
        naive = datetime(2026, 8, 29, 14, 0)
        with pytest.raises(ValueError, match="timezone-aware"):
            Trade("AAPL", 10.0, 1.0, naive, naive)

    def test_stats_are_reported(self):
        b = BarBuilder(10.0)
        b.add(trade())
        b.add(trade(offset_s=11))
        s = b.stats()
        assert s["trades_seen"] == 2
        assert s["bars_emitted"] == 1
        assert s["open_bars"] == 1


class TestTradeLatency:
    def test_measures_venue_to_receipt(self):
        t = Trade(
            "AAPL", 100.0, 1.0,
            event_ts=BASE,
            ingest_ts=BASE + timedelta(milliseconds=250),
        )
        assert t.latency_ms == pytest.approx(250.0)
