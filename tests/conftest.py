"""Shared test fixtures and path setup."""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

# Make the repo root importable so `packages.*` and `services.*` resolve
# without requiring an editable install.
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from packages.schemas import DataSource, MarketTick  # noqa: E402


# Module-level constant rather than only a fixture: Hypothesis property tests
# cannot take function-scoped fixtures, and this value is immutable anyway.
BASE_TS = datetime(2026, 8, 28, 13, 30, 0, tzinfo=timezone.utc)


@pytest.fixture
def base_ts() -> datetime:
    """A fixed, timezone-aware origin so tests never depend on wall clock."""
    return BASE_TS


def make_ticks(
    base_ts: datetime,
    n: int,
    *,
    symbol: str = "AAPL",
    interval_s: float = 60.0,
    source: DataSource = DataSource.REPLAY,
    start_price: float = 100.0,
) -> list[MarketTick]:
    """Build ``n`` evenly spaced bars with a deterministic price walk.

    The walk is a fixed sine so tests are reproducible without seeding an RNG
    and without any random component leaking into fixtures.
    """
    import math

    ticks: list[MarketTick] = []
    for i in range(n):
        close = start_price + math.sin(i / 5.0) * 2.0
        open_ = start_price + math.sin((i - 1) / 5.0) * 2.0
        high = max(open_, close) + 0.25
        low = min(open_, close) - 0.25
        ticks.append(
            MarketTick.from_bar(
                source=source,
                symbol=symbol,
                event_ts=base_ts + timedelta(seconds=i * interval_s),
                open=open_,
                high=high,
                low=low,
                close=close,
                volume=1_000 + i,
            )
        )
    return ticks


@pytest.fixture
def ticks_factory(base_ts: datetime):
    """Factory fixture wrapping :func:`make_ticks` with the fixed origin."""

    def _factory(n: int, **kwargs) -> list[MarketTick]:
        return make_ticks(base_ts, n, **kwargs)

    return _factory


@pytest.fixture(autouse=True)
def _isolate_from_local_dotenv(monkeypatch):
    """Stop the developer's .env leaking into tests.

    ``get_settings()`` loads .env so the CLIs pick up credentials. Inside the
    suite that is actively harmful: a test that does
    ``monkeypatch.delenv("GROQ_API_KEY")`` to assert the missing-key error
    would have the key put straight back by the loader, and the suite would
    pass or fail depending on whether the person running it happens to have
    configured a provider. Tests must not depend on that.

    Autouse so no test has to remember. Anything that genuinely wants to
    exercise the loader should call ``services.config.load_dotenv`` directly
    with an explicit path.
    """
    monkeypatch.setattr("services.config.load_dotenv", lambda *a, **k: 0)

    # Also clear provider keys, so a shell that already exports one does not
    # change which branch a test takes.
    for var in (
        "GROQ_API_KEY", "OPENROUTER_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY",
        "GROQ_MODEL", "OPENROUTER_MODEL", "GEMINI_MODEL", "OPENAI_MODEL",
        "LLM_PROVIDER",
    ):
        monkeypatch.delenv(var, raising=False)
