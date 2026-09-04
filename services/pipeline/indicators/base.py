"""Shared machinery for incremental indicators.

Every indicator here is a *stateful operator*: it holds bounded state, accepts
one bar at a time, and returns the updated value in O(1). None of them keep or
rescan history, which is what claim C-09's "constant time" actually requires.
``benchmarks/latency.py --stage indicators`` proves the property empirically by
showing per-tick cost flat as history grows; a rising line means an
implementation regressed to a rescan.

Warm-up is modelled explicitly. An indicator that has not seen enough bars
returns ``None``, never a partial or zero value. Zero is a legitimate reading
for MACD and a meaningful one for RSI, so using it as a stand-in for "not ready"
would make an un-warmed indicator indistinguishable from a real signal — the
same defect this project is auditing elsewhere.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections import deque
from typing import Generic, TypeVar

T = TypeVar("T")


class Indicator(ABC, Generic[T]):
    """One incremental indicator over a single symbol's bar stream.

    Instances are per-symbol and not thread-safe; the pipeline keeps one per
    (symbol, indicator) pair.
    """

    __slots__ = ("_count",)

    def __init__(self) -> None:
        self._count = 0

    @property
    def count(self) -> int:
        """Bars consumed so far."""
        return self._count

    @property
    @abstractmethod
    def warmup_period(self) -> int:
        """Bars required before :meth:`value` is meaningful."""

    @property
    def is_warm(self) -> bool:
        return self._count >= self.warmup_period

    @property
    @abstractmethod
    def value(self) -> T | None:
        """Current value, or ``None`` while still warming up."""

    @abstractmethod
    def _observe(self, **kwargs: float) -> None:
        """Fold one bar into the operator's state."""

    def update(self, **kwargs: float) -> T | None:
        """Consume one bar and return the new value (``None`` until warm)."""
        self._observe(**kwargs)
        self._count += 1
        return self.value


class RollingMoments:
    """Rolling mean and population variance over a fixed window, in O(1).

    Maintains running sums of ``x`` and ``x**2`` over a bounded deque, so each
    update is one add and one evict regardless of window size.

    On numerical stability: the textbook alternative is Welford's algorithm,
    but Welford has no numerically sound *removal* step — subtracting a
    departing sample re-introduces the catastrophic cancellation Welford exists
    to avoid, and the error accumulates without bound over a long stream. The
    sum-of-squares form used here has a known weakness of its own (cancellation
    when the mean is large relative to the spread, which is the normal case for
    equity prices), so variance is computed via the *centred* form
    ``E[(x - mean)^2]`` reconstructed from the sums and then clamped at zero.
    Parity against pandas' batch ``rolling().std(ddof=0)`` is asserted in
    tests/indicators/test_parity.py, which is what actually establishes the
    error stays inside tolerance on real price data.
    """

    __slots__ = ("_window", "_buf", "_sum", "_sumsq")

    def __init__(self, window: int) -> None:
        if window < 1:
            raise ValueError(f"window must be >= 1, got {window}")
        self._window = window
        self._buf: deque[float] = deque(maxlen=window)
        self._sum = 0.0
        self._sumsq = 0.0

    def push(self, x: float) -> None:
        if len(self._buf) == self._window:
            old = self._buf[0]  # evicted by the maxlen deque on append
            self._sum -= old
            self._sumsq -= old * old
        self._buf.append(x)
        self._sum += x
        self._sumsq += x * x

    def __len__(self) -> int:
        return len(self._buf)

    @property
    def full(self) -> bool:
        return len(self._buf) == self._window

    @property
    def mean(self) -> float:
        n = len(self._buf)
        return self._sum / n if n else 0.0

    @property
    def variance(self) -> float:
        """Population variance (ddof=0), matching pandas' ``std(ddof=0)``."""
        n = len(self._buf)
        if n == 0:
            return 0.0
        var = self._sumsq / n - (self._sum / n) ** 2
        # Cancellation can push a mathematically non-negative quantity a few
        # ulps below zero; clamp rather than propagate a NaN from sqrt.
        return var if var > 0.0 else 0.0

    @property
    def std(self) -> float:
        return self.variance**0.5


class EMA:
    """Recursive exponential moving average, O(1) per update.

    Seeded with the first observation and updated as
    ``ema += alpha * (x - ema)``. This matches pandas'
    ``ewm(..., adjust=False)``, which is what the reference implementations in
    the parity tests use, so agreement there is exact rather than approximate.

    ``alpha`` is given directly rather than via ``span`` so Wilder smoothing
    (``alpha = 1/n``) and classical EMA (``alpha = 2/(n+1)``) can share one
    implementation without a flag.
    """

    __slots__ = ("_alpha", "_value", "_initialised")

    def __init__(self, alpha: float) -> None:
        if not 0.0 < alpha <= 1.0:
            raise ValueError(f"alpha must be in (0, 1], got {alpha}")
        self._alpha = alpha
        self._value = 0.0
        self._initialised = False

    @classmethod
    def from_span(cls, span: int) -> "EMA":
        """Classical EMA: ``alpha = 2 / (span + 1)``."""
        if span < 1:
            raise ValueError(f"span must be >= 1, got {span}")
        return cls(2.0 / (span + 1.0))

    @classmethod
    def wilder(cls, period: int) -> "EMA":
        """Wilder's smoothing: ``alpha = 1 / period``."""
        if period < 1:
            raise ValueError(f"period must be >= 1, got {period}")
        return cls(1.0 / period)

    def push(self, x: float) -> float:
        if not self._initialised:
            self._value = x
            self._initialised = True
        else:
            self._value += self._alpha * (x - self._value)
        return self._value

    @property
    def value(self) -> float | None:
        return self._value if self._initialised else None

    @property
    def initialised(self) -> bool:
        return self._initialised
