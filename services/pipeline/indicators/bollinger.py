"""Incremental Bollinger Bands.

Report claim C-09. O(1) per tick via :class:`RollingMoments`, which keeps
running sums over a bounded deque rather than re-scanning the window.

Uses population variance (``ddof=0``) to match pandas'
``rolling().std(ddof=0)``, which is what ``ta`` computes. Sample variance
(``ddof=1``) would widen every band by ``sqrt(n/(n-1))`` — about 2.6% at the
default 20-period window — so the choice is not cosmetic.
"""

from __future__ import annotations

from dataclasses import dataclass

from .base import Indicator, RollingMoments

DEFAULT_WINDOW = 20
DEFAULT_NUM_STD = 2.0


@dataclass(frozen=True, slots=True)
class BollingerValue:
    """The three bands plus the position of price within them."""

    middle: float
    upper: float
    lower: float
    bandwidth: float
    percent_b: float | None

    @property
    def width(self) -> float:
        return self.upper - self.lower


class BollingerBands(Indicator[BollingerValue]):
    """Bollinger Bands over closing prices."""

    __slots__ = ("_window", "_num_std", "_moments", "_last_close")

    def __init__(
        self, window: int = DEFAULT_WINDOW, num_std: float = DEFAULT_NUM_STD
    ) -> None:
        super().__init__()
        if window < 2:
            raise ValueError(
                f"window must be >= 2, got {window}; a 1-bar window has zero variance"
            )
        if num_std <= 0:
            raise ValueError(f"num_std must be > 0, got {num_std}")
        self._window = window
        self._num_std = num_std
        self._moments = RollingMoments(window)
        self._last_close = 0.0

    @property
    def warmup_period(self) -> int:
        return self._window

    def _observe(self, *, close: float, **_: float) -> None:
        self._moments.push(close)
        self._last_close = close

    @property
    def value(self) -> BollingerValue | None:
        if not self._moments.full:
            return None

        middle = self._moments.mean
        offset = self._num_std * self._moments.std
        upper = middle + offset
        lower = middle - offset
        width = upper - lower

        # %B is undefined when the bands collapse (zero variance, e.g. a
        # halted or perfectly flat symbol). Returning None keeps the
        # degenerate case visible instead of emitting a fabricated 0.5.
        percent_b = (self._last_close - lower) / width if width > 0.0 else None

        return BollingerValue(
            middle=middle,
            upper=upper,
            lower=lower,
            # Bandwidth is conventionally normalised by the middle band so it
            # is comparable across price levels.
            bandwidth=width / middle if middle != 0.0 else 0.0,
            percent_b=percent_b,
        )
