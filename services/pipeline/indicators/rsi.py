"""Incremental Relative Strength Index (Wilder).

Report claim C-09. O(1) per tick: two Wilder-smoothed averages and a division,
with no history retained.

**Seeding differs between the two standard definitions, and it matters for
parity testing.** Wilder's original formulation seeds the average gain and loss
with a *simple* mean of the first ``period`` changes, then switches to
recursive smoothing. The ``ta`` library instead seeds with a plain recursive
EMA from the first observation. Both are in wide use and they converge — the
seed's influence decays as ``(1 - 1/period)**n``, roughly 6e-7 after 200 bars
at ``period=14`` — but they are *not* equal early on.

This implementation follows Wilder's original SMA seeding, because that is the
definition the indicator is named for. ``tests/indicators/test_parity.py``
therefore asserts agreement with ``ta`` only after a documented warm-up, and
separately asserts exact agreement with a from-scratch Wilder reference.
Asserting exact agreement with ``ta`` from bar one would silently force the
wrong definition.
"""

from __future__ import annotations

from .base import Indicator

DEFAULT_PERIOD = 14


class RSI(Indicator[float]):
    """Wilder's RSI over closing prices."""

    __slots__ = (
        "_period",
        "_prev_close",
        "_avg_gain",
        "_avg_loss",
        "_seed_gains",
        "_seed_losses",
        "_seeded",
    )

    def __init__(self, period: int = DEFAULT_PERIOD) -> None:
        super().__init__()
        if period < 1:
            raise ValueError(f"period must be >= 1, got {period}")
        self._period = period
        self._prev_close: float | None = None
        self._avg_gain = 0.0
        self._avg_loss = 0.0
        # Bounded by `period`; discarded once seeding completes, so state stays
        # O(period) and not O(stream).
        self._seed_gains: list[float] = []
        self._seed_losses: list[float] = []
        self._seeded = False

    @property
    def warmup_period(self) -> int:
        # One bar to establish a previous close, then `period` changes.
        return self._period + 1

    def _observe(self, *, close: float, **_: float) -> None:
        if self._prev_close is None:
            self._prev_close = close
            return

        change = close - self._prev_close
        self._prev_close = close
        gain = change if change > 0.0 else 0.0
        loss = -change if change < 0.0 else 0.0

        if not self._seeded:
            self._seed_gains.append(gain)
            self._seed_losses.append(loss)
            if len(self._seed_gains) == self._period:
                self._avg_gain = sum(self._seed_gains) / self._period
                self._avg_loss = sum(self._seed_losses) / self._period
                self._seeded = True
                self._seed_gains.clear()
                self._seed_losses.clear()
            return

        # Wilder smoothing, algebraically identical to an EMA with alpha=1/n
        # but written in the accumulate-and-divide form Wilder specified.
        n = self._period
        self._avg_gain = (self._avg_gain * (n - 1) + gain) / n
        self._avg_loss = (self._avg_loss * (n - 1) + loss) / n

    @property
    def value(self) -> float | None:
        if not self._seeded:
            return None
        if self._avg_loss == 0.0:
            # No downward movement in the window. RSI is 100 by definition;
            # computing 100 - 100/(1 + inf) would work but relies on float
            # infinity arithmetic, so it is stated explicitly instead.
            return 100.0 if self._avg_gain > 0.0 else 50.0
        rs = self._avg_gain / self._avg_loss
        return 100.0 - (100.0 / (1.0 + rs))

    @property
    def average_gain(self) -> float:
        return self._avg_gain

    @property
    def average_loss(self) -> float:
        return self._avg_loss
