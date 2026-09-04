"""Verify the indicators are incremental, and that the check can fail.

The parity tests prove the *values* are right. They would pass just as happily
for an implementation that stores all history and recomputes from scratch on
every tick — which is precisely what claim C-09 ("constant time") and claim
C-01 ("no batch recompute") deny.

This module asserts two things:

1. Every shipped indicator holds bounded state and flat per-tick cost.
2. The check is not vacuous — a deliberately O(n) rescanning operator is
   *detected*. A flatness test that cannot fail proves nothing, so the negative
   control is as important as the positive one.
"""

from __future__ import annotations

import sys
import time

import numpy as np
import pytest

from services.pipeline.indicators.bollinger import BollingerBands
from services.pipeline.indicators.heikin_ashi import HeikinAshi
from services.pipeline.indicators.macd import MACD
from services.pipeline.indicators.rsi import RSI
from services.pipeline.indicators.vol import Volatility

SHALLOW = 500
DEEP = 20_000
PROBE = 400

# The negative control is O(n) per tick, so warming it to DEEP would cost
# O(DEEP**2) -- around 200M list operations, minutes of wall clock. It gets its
# own shallower pair, still a 12x depth increase, which is ample to separate
# linear growth from flat.
CONTROL_SHALLOW = 250
CONTROL_DEEP = 3_000
CONTROL_PROBE = 150

# Wall-clock ratios on a shared CI runner are noisy; the separation between
# O(1) (~1x) and O(n) over a 40x depth increase (~40x) is wide enough that a
# 5x ceiling distinguishes them without flaking.
FLATNESS_CEILING = 5.0


class RescanningRSI:
    """Deliberately non-incremental RSI. Negative control only.

    Keeps every close it has seen and recomputes the whole average gain/loss
    on each update. Produces correct values and would sail through the parity
    suite, which is exactly the failure mode being guarded against.
    """

    def __init__(self, period: int = 14) -> None:
        self._period = period
        self._closes: list[float] = []

    def update(self, *, close: float, **_: float) -> float | None:
        self._closes.append(close)
        if len(self._closes) <= self._period:
            return None
        # The whole point: an O(n) pass on every single tick.
        deltas = [b - a for a, b in zip(self._closes, self._closes[1:])]
        gains = [d if d > 0 else 0.0 for d in deltas]
        losses = [-d if d < 0 else 0.0 for d in deltas]
        avg_gain = sum(gains) / len(gains)
        avg_loss = sum(losses) / len(losses)
        if avg_loss == 0.0:
            return 100.0
        return 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)


@pytest.fixture(scope="module")
def series() -> dict[str, np.ndarray]:
    rng = np.random.default_rng(7)
    n = DEEP + PROBE + 10
    close = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.006, n)))
    intrabar = np.abs(rng.normal(0.0, 0.003, n)) * close
    open_ = np.concatenate([[100.0], close[:-1]])
    return {
        "open": open_,
        "high": np.maximum(open_, close) + intrabar,
        "low": np.maximum(np.minimum(open_, close) - intrabar, 0.01),
        "close": close,
    }


def _growth_ratio(
    factory,
    series: dict[str, np.ndarray],
    *,
    shallow: int = SHALLOW,
    deep: int = DEEP,
    probe: int = PROBE,
) -> float:
    """Median per-tick cost at ``deep`` divided by the same at ``shallow``."""
    o, h, l, c = series["open"], series["high"], series["low"], series["close"]

    def probe_at(depth: int) -> float:
        ind = factory()
        for i in range(depth):
            ind.update(open=o[i], high=h[i], low=l[i], close=c[i])
        timings = []
        clock = time.perf_counter
        for i in range(depth, depth + probe):
            start = clock()
            ind.update(open=o[i], high=h[i], low=l[i], close=c[i])
            timings.append(clock() - start)
        timings.sort()
        return timings[len(timings) // 2]

    shallow_us = probe_at(shallow)
    deep_us = probe_at(deep)
    return deep_us / shallow_us if shallow_us > 0 else float("inf")


class TestConstantTime:
    @pytest.mark.parametrize(
        "name, factory",
        [
            ("RSI", lambda: RSI(14)),
            ("MACD", MACD),
            ("Bollinger", lambda: BollingerBands(20, 2.0)),
            ("HeikinAshi", HeikinAshi),
            ("Volatility", lambda: Volatility(20)),
        ],
    )
    def test_per_tick_cost_is_flat(self, name, factory, series):
        ratio = _growth_ratio(factory, series)
        assert ratio <= FLATNESS_CEILING, (
            f"{name} per-tick cost grew {ratio:.1f}x across a "
            f"{DEEP // SHALLOW}x depth increase; it is not O(1), so claim "
            f"C-09 does not hold for it"
        )

    def test_check_detects_a_rescanning_implementation(self, series):
        """Negative control: the flatness check must be able to fail."""
        ratio = _growth_ratio(
            RescanningRSI,
            series,
            shallow=CONTROL_SHALLOW,
            deep=CONTROL_DEEP,
            probe=CONTROL_PROBE,
        )
        assert ratio > FLATNESS_CEILING, (
            f"the O(n) control only grew {ratio:.1f}x across a "
            f"{CONTROL_DEEP // CONTROL_SHALLOW}x depth increase, below the "
            f"{FLATNESS_CEILING}x ceiling — the flatness check is not "
            f"sensitive enough to detect a batch recompute"
        )


class TestBoundedState:
    """Constant time is necessary but not sufficient; state must also be bounded.

    An operator could be O(1) per tick while leaking memory without limit,
    which fails claim C-01 for a long-running stream just as surely.
    """

    @pytest.mark.parametrize(
        "name, factory",
        [
            ("RSI", lambda: RSI(14)),
            ("MACD", MACD),
            ("Bollinger", lambda: BollingerBands(20, 2.0)),
            ("HeikinAshi", HeikinAshi),
            ("Volatility", lambda: Volatility(20)),
        ],
    )
    def test_state_does_not_grow_with_stream_length(self, name, factory, series):
        o, h, l, c = series["open"], series["high"], series["low"], series["close"]

        def size_after(n: int) -> int:
            ind = factory()
            for i in range(n):
                ind.update(open=o[i], high=h[i], low=l[i], close=c[i])
            return _deep_size(ind)

        small = size_after(200)
        large = size_after(20_000)
        assert large <= small, (
            f"{name} retained more state after 20,000 bars ({large} bytes) "
            f"than after 200 ({small} bytes); its state is not bounded"
        )

    def test_control_state_does_grow(self, series):
        """Negative control for the bounded-state check."""
        o, h, l, c = series["open"], series["high"], series["low"], series["close"]

        def size_after(n: int) -> int:
            ind = RescanningRSI()
            for i in range(n):
                ind.update(open=o[i], high=h[i], low=l[i], close=c[i])
            return _deep_size(ind)

        assert size_after(CONTROL_DEEP) > size_after(200) * 5


def _deep_size(obj: object, _seen: set[int] | None = None) -> int:
    """Recursive ``sys.getsizeof``, following slots, dicts, and containers.

    A shallow ``getsizeof`` on a slotted object returns a constant regardless
    of what its attributes hold, which would make the bounded-state test pass
    for everything.
    """
    _seen = _seen if _seen is not None else set()
    if id(obj) in _seen:
        return 0
    _seen.add(id(obj))

    size = sys.getsizeof(obj)

    if isinstance(obj, (str, bytes, bytearray, int, float, bool, type(None))):
        return size
    if isinstance(obj, dict):
        return size + sum(
            _deep_size(k, _seen) + _deep_size(v, _seen) for k, v in obj.items()
        )
    if isinstance(obj, (list, tuple, set, frozenset)) or hasattr(obj, "__iter__") and not hasattr(obj, "__dict__") and not hasattr(obj, "__slots__"):
        try:
            return size + sum(_deep_size(i, _seen) for i in obj)
        except TypeError:
            return size

    for attr in getattr(type(obj), "__slots__", ()):
        if hasattr(obj, attr):
            size += _deep_size(getattr(obj, attr), _seen)
    if hasattr(obj, "__dict__"):
        size += _deep_size(vars(obj), _seen)
    return size
