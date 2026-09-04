"""US equity session calendar, and 24/7 handling for crypto.

Pure functions over an explicit ``now``, so every branch — including "the
market is closed and the next open is Monday" — is testable at any hour
without waiting for a real session. That matters here: most development on this
happens outside market hours, and a source that is silent because the venue is
shut must be distinguishable from one that is silent because it is broken.

**Scope, stated plainly.** This models the regular NYSE/Nasdaq session and the
standard US market holidays, in exchange-local time with DST handled by the
tz database. It does **not** model half-days (the 13:00 ET closes around
Thanksgiving, Christmas Eve and Independence Day), and it does not fetch a
live exchange calendar. On a half-day it will report the session open until
16:00 ET when the venue has already closed at 13:00; the feed simply goes
quiet early. Use ``pandas_market_calendars`` if exact half-day handling
matters.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from services.ports.market_source import SessionState

ET = ZoneInfo("America/New_York")

# Regular trading hours, exchange-local. DST comes from the tz database.
RTH_OPEN = time(9, 30)
RTH_CLOSE = time(16, 0)
PRE_MARKET_OPEN = time(4, 0)
AFTER_HOURS_CLOSE = time(20, 0)

# Suffixes Yahoo uses for instruments that never close.
CRYPTO_SUFFIXES = ("-USD", "-USDT", "-EUR", "-GBP")
FX_SUFFIX = "=X"


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """The nth given weekday of a month (n=1 is the first)."""
    d = date(year, month, 1)
    offset = (weekday - d.weekday()) % 7
    return d + timedelta(days=offset + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> date:
    """The last given weekday of a month."""
    d = date(year, month + 1, 1) - timedelta(days=1) if month < 12 else date(year, 12, 31)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def _observed(d: date) -> date:
    """Shift a weekend holiday to the observed weekday, per NYSE rules."""
    if d.weekday() == 5:  # Saturday -> observed Friday
        return d - timedelta(days=1)
    if d.weekday() == 6:  # Sunday -> observed Monday
        return d + timedelta(days=1)
    return d


def market_holidays(year: int) -> set[date]:
    """NYSE/Nasdaq full-day closures for a year.

    Computed rather than hardcoded so the calendar does not silently expire.
    Good Friday is the one that needs real work: it is the Friday before
    Easter, and Easter needs the anonymous Gregorian algorithm.
    """
    holidays = {
        _observed(date(year, 1, 1)),                    # New Year's Day
        _nth_weekday(year, 1, 0, 3),                    # MLK Jr Day (3rd Mon Jan)
        _nth_weekday(year, 2, 0, 3),                    # Washington's Birthday
        _last_weekday(year, 5, 0),                      # Memorial Day (last Mon May)
        _observed(date(year, 6, 19)),                   # Juneteenth
        _observed(date(year, 7, 4)),                    # Independence Day
        _nth_weekday(year, 9, 0, 1),                    # Labor Day (1st Mon Sep)
        _nth_weekday(year, 11, 3, 4),                   # Thanksgiving (4th Thu Nov)
        _observed(date(year, 12, 25)),                  # Christmas
    }
    holidays.add(_good_friday(year))
    return holidays


def easter_sunday(year: int) -> date:
    """Easter Sunday, by the anonymous Gregorian algorithm.

    Spelled out in full rather than compressed: the shortened variants of this
    computation are easy to transcribe subtly wrong, and a wrong Easter moves
    Good Friday to a day the exchange is actually open. Checked against known
    values in tests (2026-04-05, 2027-03-28).
    """
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    ell = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * ell) // 451
    month, day = divmod(h + ell - 7 * m + 114, 31)
    return date(year, month, day + 1)


def _good_friday(year: int) -> date:
    """Two days before Easter Sunday."""
    return easter_sunday(year) - timedelta(days=2)


def is_always_open(symbol: str) -> bool:
    """True for crypto and FX, which do not have a session."""
    s = symbol.upper()
    return s.endswith(CRYPTO_SUFFIXES) or s.endswith(FX_SUFFIX)


def is_trading_day(d: date) -> bool:
    return d.weekday() < 5 and d not in market_holidays(d.year)


def session_state(now: datetime, *, symbol: str | None = None) -> SessionState:
    """Where the venue is in its day.

    ``now`` is required rather than defaulted to the clock, so tests can place
    themselves anywhere in the calendar.
    """
    if symbol is not None and is_always_open(symbol):
        return SessionState.ALWAYS_OPEN

    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")

    local = now.astimezone(ET)
    if not is_trading_day(local.date()):
        return SessionState.CLOSED

    t = local.time()
    if RTH_OPEN <= t < RTH_CLOSE:
        return SessionState.OPEN
    if PRE_MARKET_OPEN <= t < RTH_OPEN:
        return SessionState.PRE_MARKET
    if RTH_CLOSE <= t < AFTER_HOURS_CLOSE:
        return SessionState.AFTER_HOURS
    return SessionState.CLOSED


def next_open(now: datetime) -> datetime:
    """When the next regular session begins, in UTC.

    Drives the dashboard's "market closed, next open ..." message, so a quiet
    board is explained rather than merely blank.
    """
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")

    local = now.astimezone(ET)
    candidate = local.date()

    # Today still counts if the open has not passed yet.
    if not (is_trading_day(candidate) and local.time() < RTH_OPEN):
        candidate += timedelta(days=1)

    # A run of holidays plus a weekend is at most a few days; 10 is ample and
    # bounds the loop rather than trusting the calendar to terminate it.
    for _ in range(10):
        if is_trading_day(candidate):
            return datetime.combine(candidate, RTH_OPEN, tzinfo=ET).astimezone(timezone.utc)
        candidate += timedelta(days=1)

    raise RuntimeError(f"no trading day found within 10 days of {now.isoformat()}")


@dataclass(frozen=True, slots=True)
class SessionInfo:
    """A rendered summary for logs, /health and the dashboard."""

    state: SessionState
    next_open_utc: datetime | None
    message: str


def describe_session(now: datetime, symbols: list[str] | None = None) -> SessionInfo:
    """Summarise the session for a symbol set.

    A mixed set (equities plus crypto) reports the equity session, since that
    is the one that goes quiet and needs explaining.
    """
    equities = [s for s in (symbols or []) if not is_always_open(s)]
    if symbols and not equities:
        return SessionInfo(
            SessionState.ALWAYS_OPEN, None, "crypto/FX — trades continuously, no session"
        )

    state = session_state(now)
    if state is SessionState.OPEN:
        return SessionInfo(state, None, "US regular session open")

    nxt = next_open(now)
    hours = (nxt - now).total_seconds() / 3600.0
    label = {
        SessionState.PRE_MARKET: "pre-market",
        SessionState.AFTER_HOURS: "after hours",
        SessionState.CLOSED: "market closed",
    }[state]
    return SessionInfo(
        state,
        nxt,
        f"{label} — next open {nxt.strftime('%a %H:%M UTC')} (in {hours:.1f}h)",
    )
