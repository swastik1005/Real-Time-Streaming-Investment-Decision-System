"""Session-calendar tests.

Every case pins an explicit ``now``, so "the market is closed and the next open
is Tuesday because Monday is Labor Day" is testable at any hour. Most work on
this happens outside market hours, and a source that is silent because the
venue is shut has to be distinguishable from one that is silent because it
broke.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from services.ingest.market_hours import (
    ET,
    describe_session,
    is_always_open,
    is_trading_day,
    market_holidays,
    next_open,
    session_state,
)
from services.ports.market_source import SessionState


def et(y, m, d, hh, mm=0) -> datetime:
    """A timestamp in exchange-local time, converted to UTC."""
    return datetime(y, m, d, hh, mm, tzinfo=ET).astimezone(timezone.utc)


class TestSessionState:
    @pytest.mark.parametrize(
        "hour, minute, expected",
        [
            (3, 0, SessionState.CLOSED),
            (4, 0, SessionState.PRE_MARKET),
            (9, 29, SessionState.PRE_MARKET),
            (9, 30, SessionState.OPEN),
            (12, 0, SessionState.OPEN),
            (15, 59, SessionState.OPEN),
            (16, 0, SessionState.AFTER_HOURS),
            (19, 59, SessionState.AFTER_HOURS),
            (20, 0, SessionState.CLOSED),
            (23, 30, SessionState.CLOSED),
        ],
    )
    def test_weekday_boundaries(self, hour, minute, expected):
        # 2026-08-26 is a Wednesday.
        assert session_state(et(2026, 8, 26, hour, minute)) is expected

    def test_weekend_is_closed_even_at_midday(self):
        assert session_state(et(2026, 8, 29, 12, 0)) is SessionState.CLOSED  # Saturday
        assert session_state(et(2026, 8, 30, 12, 0)) is SessionState.CLOSED  # Sunday

    def test_holiday_is_closed_even_on_a_weekday(self):
        # 2026-07-03 is the observed Independence Day (July 4 falls Saturday).
        assert session_state(et(2026, 7, 3, 12, 0)) is SessionState.CLOSED

    def test_crypto_is_always_open(self):
        for symbol in ("BTC-USD", "ETH-USD", "eur=x"):
            assert session_state(et(2026, 8, 29, 3, 0), symbol=symbol) is SessionState.ALWAYS_OPEN

    def test_naive_datetime_is_rejected(self):
        with pytest.raises(ValueError, match="timezone-aware"):
            session_state(datetime(2026, 8, 26, 12, 0))

    def test_dst_is_handled_by_the_tz_database(self):
        """13:30 UTC is the open in summer; 14:30 UTC in winter."""
        summer = datetime(2026, 8, 26, 13, 30, tzinfo=timezone.utc)
        winter = datetime(2026, 1, 14, 14, 30, tzinfo=timezone.utc)
        assert session_state(summer) is SessionState.OPEN
        assert session_state(winter) is SessionState.OPEN
        # An hour earlier is pre-market in each case.
        assert session_state(datetime(2026, 8, 26, 12, 30, tzinfo=timezone.utc)) is SessionState.PRE_MARKET
        assert session_state(datetime(2026, 1, 14, 13, 30, tzinfo=timezone.utc)) is SessionState.PRE_MARKET


class TestAlwaysOpen:
    @pytest.mark.parametrize("symbol", ["BTC-USD", "ETH-USD", "SOL-USDT", "EUR=X"])
    def test_detects_crypto_and_fx(self, symbol):
        assert is_always_open(symbol)

    @pytest.mark.parametrize("symbol", ["AAPL", "MSFT", "BRK.B"])
    def test_equities_are_not_always_open(self, symbol):
        assert not is_always_open(symbol)


class TestHolidays:
    def test_computes_the_standard_closures(self):
        h = market_holidays(2026)
        assert date(2026, 1, 1) in h        # New Year's Day
        assert date(2026, 1, 19) in h       # MLK, 3rd Monday
        assert date(2026, 5, 25) in h       # Memorial Day, last Monday
        assert date(2026, 9, 7) in h        # Labor Day, 1st Monday
        assert date(2026, 11, 26) in h      # Thanksgiving, 4th Thursday
        assert date(2026, 12, 25) in h      # Christmas

    def test_good_friday_is_included(self):
        # Easter 2026 is April 5, so Good Friday is April 3.
        assert date(2026, 4, 3) in market_holidays(2026)
        # Easter 2027 is March 28, so Good Friday is March 26.
        assert date(2027, 3, 26) in market_holidays(2027)

    def test_weekend_holidays_shift_to_the_observed_day(self):
        # July 4 2026 is a Saturday, observed Friday July 3.
        h = market_holidays(2026)
        assert date(2026, 7, 3) in h
        assert date(2026, 7, 4) not in h

    def test_calendar_does_not_expire(self):
        """Computed, not hardcoded, so a future year still resolves."""
        for year in (2027, 2030, 2040):
            assert len(market_holidays(year)) >= 9

    def test_trading_day_excludes_weekends_and_holidays(self):
        assert is_trading_day(date(2026, 8, 26))       # Wednesday
        assert not is_trading_day(date(2026, 8, 29))   # Saturday
        assert not is_trading_day(date(2026, 12, 25))  # Christmas


class TestNextOpen:
    def test_same_day_before_the_open(self):
        nxt = next_open(et(2026, 8, 26, 6, 0))
        assert nxt.astimezone(ET).date() == date(2026, 8, 26)
        assert nxt.astimezone(ET).hour == 9

    def test_next_day_after_the_close(self):
        nxt = next_open(et(2026, 8, 26, 17, 0))
        assert nxt.astimezone(ET).date() == date(2026, 8, 27)

    def test_saturday_skips_to_monday(self):
        nxt = next_open(et(2026, 8, 29, 12, 0))
        assert nxt.astimezone(ET).date() == date(2026, 8, 31)  # Monday

    def test_skips_a_holiday_monday(self):
        """Labor Day 2026 is Monday Sept 7, so Saturday rolls to Tuesday."""
        nxt = next_open(et(2026, 9, 5, 12, 0))
        assert nxt.astimezone(ET).date() == date(2026, 9, 8)

    def test_result_is_utc(self):
        assert next_open(et(2026, 8, 29, 12, 0)).tzinfo is timezone.utc

    def test_naive_datetime_is_rejected(self):
        with pytest.raises(ValueError, match="timezone-aware"):
            next_open(datetime(2026, 8, 26, 12, 0))


class TestDescribeSession:
    def test_open_session_needs_no_next_open(self):
        info = describe_session(et(2026, 8, 26, 12, 0), ["AAPL"])
        assert info.state is SessionState.OPEN
        assert info.next_open_utc is None
        assert "open" in info.message

    def test_closed_session_explains_itself(self):
        """A quiet board must say why, not just be blank."""
        info = describe_session(et(2026, 8, 29, 12, 0), ["AAPL", "MSFT"])
        assert info.state is SessionState.CLOSED
        assert info.next_open_utc is not None
        assert "next open" in info.message and "Mon" in info.message

    def test_crypto_only_reports_continuous(self):
        info = describe_session(et(2026, 8, 29, 12, 0), ["BTC-USD", "ETH-USD"])
        assert info.state is SessionState.ALWAYS_OPEN
        assert info.next_open_utc is None

    def test_mixed_set_reports_the_equity_session(self):
        """The equity half is the part that goes quiet and needs explaining."""
        info = describe_session(et(2026, 8, 29, 12, 0), ["AAPL", "BTC-USD"])
        assert info.state is SessionState.CLOSED

    def test_no_symbols_reports_the_equity_session(self):
        assert describe_session(et(2026, 8, 26, 12, 0)).state is SessionState.OPEN


class TestEasterComputation:
    """Good Friday moves with Easter, and a wrong Easter marks an open day shut.

    An earlier compressed variant of the algorithm returned 2026-04-07 — the
    Tuesday *after* Easter — which would have closed the calendar on a trading
    day and opened it on a holiday.
    """

    @pytest.mark.parametrize(
        "year, expected",
        [
            (2024, date(2024, 3, 31)),
            (2025, date(2025, 4, 20)),
            (2026, date(2026, 4, 5)),
            (2027, date(2027, 3, 28)),
            (2030, date(2030, 4, 21)),
        ],
    )
    def test_matches_known_easter_dates(self, year, expected):
        from services.ingest.market_hours import easter_sunday

        assert easter_sunday(year) == expected

    def test_easter_always_falls_on_a_sunday(self):
        from services.ingest.market_hours import easter_sunday

        for year in range(2024, 2045):
            assert easter_sunday(year).weekday() == 6, f"{year} Easter is not a Sunday"

    def test_good_friday_always_falls_on_a_friday(self):
        for year in range(2024, 2045):
            gf = min(
                d for d in market_holidays(year) if d.month in (3, 4) and d.weekday() == 4
            )
            assert gf.weekday() == 4
