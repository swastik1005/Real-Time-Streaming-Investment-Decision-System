"""Incremental Heikin Ashi candle construction.

Report claim C-09. Genuinely recursive by definition — each candle depends on
the previous HA candle — so O(1) per tick with two floats of state.

Definition::

    ha_close = (open + high + low + close) / 4
    ha_open  = (prev_ha_open + prev_ha_close) / 2      [first bar: (open + close) / 2]
    ha_high  = max(high, ha_open, ha_close)
    ha_low   = min(low,  ha_open, ha_close)

The first bar has no predecessor, and the seeding convention varies between
implementations: some use ``(open + close) / 2``, others take the raw open.
This uses the ``(open + close) / 2`` midpoint, which is the form in Pauna's
smoothed Heikin-Ashi paper cited as reference [3] in the report. Because the
recursion averages, the seed's influence halves every bar and is below 1e-9
within about 30 bars — the parity test asserts both the exact recursion and
that convergence.
"""

from __future__ import annotations

from dataclasses import dataclass

from .base import Indicator


@dataclass(frozen=True, slots=True)
class HeikinAshiCandle:
    """One smoothed candle."""

    ha_open: float
    ha_high: float
    ha_low: float
    ha_close: float

    @property
    def is_bullish(self) -> bool:
        return self.ha_close >= self.ha_open

    @property
    def body(self) -> float:
        return abs(self.ha_close - self.ha_open)


class HeikinAshi(Indicator[HeikinAshiCandle]):
    """Heikin Ashi candles from raw OHLC bars."""

    __slots__ = ("_prev_open", "_prev_close", "_current")

    def __init__(self) -> None:
        super().__init__()
        self._prev_open: float | None = None
        self._prev_close: float | None = None
        self._current: HeikinAshiCandle | None = None

    @property
    def warmup_period(self) -> int:
        # Defined from the first bar; the seed influence decays geometrically.
        return 1

    def _observe(
        self, *, open: float, high: float, low: float, close: float, **_: float
    ) -> None:
        ha_close = (open + high + low + close) / 4.0

        if self._prev_open is None or self._prev_close is None:
            ha_open = (open + close) / 2.0
        else:
            ha_open = (self._prev_open + self._prev_close) / 2.0

        ha_high = max(high, ha_open, ha_close)
        ha_low = min(low, ha_open, ha_close)

        self._current = HeikinAshiCandle(
            ha_open=ha_open, ha_high=ha_high, ha_low=ha_low, ha_close=ha_close
        )
        self._prev_open = ha_open
        self._prev_close = ha_close

    @property
    def value(self) -> HeikinAshiCandle | None:
        return self._current
