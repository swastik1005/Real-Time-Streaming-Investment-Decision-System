"""Incremental MACD: recursive EMAs, signal line, histogram.

Report claim C-09. O(1) per tick — three recursive EMAs, no history.

Seeded from the first observation, matching pandas' ``ewm(adjust=False)``,
which is what ``ta`` uses. Parity against ``ta`` is therefore exact to floating
point rather than merely close, and the parity test asserts it that way.
"""

from __future__ import annotations

from dataclasses import dataclass

from .base import EMA, Indicator

DEFAULT_FAST = 12
DEFAULT_SLOW = 26
DEFAULT_SIGNAL = 9


@dataclass(frozen=True, slots=True)
class MACDValue:
    """MACD line, its signal line, and the histogram between them."""

    macd: float
    signal: float
    histogram: float


class MACD(Indicator[MACDValue]):
    """Moving Average Convergence Divergence over closing prices."""

    __slots__ = ("_fast", "_slow", "_signal", "_slow_period", "_signal_period")

    def __init__(
        self,
        fast: int = DEFAULT_FAST,
        slow: int = DEFAULT_SLOW,
        signal: int = DEFAULT_SIGNAL,
    ) -> None:
        super().__init__()
        if fast < 1 or slow < 1 or signal < 1:
            raise ValueError(
                f"periods must be >= 1, got fast={fast}, slow={slow}, signal={signal}"
            )
        if fast >= slow:
            raise ValueError(
                f"fast period must be < slow period, got fast={fast}, slow={slow}. "
                "A fast EMA at or above the slow one inverts the indicator's sign."
            )
        self._fast = EMA.from_span(fast)
        self._slow = EMA.from_span(slow)
        self._signal = EMA.from_span(signal)
        self._slow_period = slow
        self._signal_period = signal

    @property
    def warmup_period(self) -> int:
        # The recursion produces a value immediately, but it is dominated by
        # the seed until the slow EMA and then the signal EMA have span-many
        # bars behind them. Reporting the honest figure keeps un-warmed values
        # out of the feature vector.
        return self._slow_period + self._signal_period

    def _observe(self, *, close: float, **_: float) -> None:
        fast = self._fast.push(close)
        slow = self._slow.push(close)
        self._signal.push(fast - slow)

    @property
    def value(self) -> MACDValue | None:
        if not self._signal.initialised:
            return None
        fast = self._fast.value
        slow = self._slow.value
        signal = self._signal.value
        assert fast is not None and slow is not None and signal is not None
        macd = fast - slow
        return MACDValue(macd=macd, signal=signal, histogram=macd - signal)

    @property
    def raw_value(self) -> MACDValue | None:
        """Value regardless of warm-up, for parity testing against pandas.

        Batch implementations emit from the first bar, so comparing only warm
        values would leave the early recursion untested. Not for pipeline use.
        """
        return self.value
