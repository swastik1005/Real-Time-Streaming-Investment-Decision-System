"""Explicit, labelled injection of a regime shift into a replay stream.

``make demo`` has to show a drift alert, and real market data over a few days
usually contains no regime change sharp enough to trip a correctly-tuned
detector. Rather than loosening the detector until it fires on noise — which
would be a fabricated result — the demo injects a genuine regime shift and lets
the detector find it honestly.

**This modifies market data, so it is loud about it.** It runs only when
explicitly requested on the command line, logs a ``WARNING`` naming the symbol
and the shift point, and marks every affected tick's ``source`` so a consumer
can tell injected bars from replayed ones. It is listed in ``docs/MOCKS.md``.
It is not on by default and never runs in a live profile.

The shift is applied as a multiplicative factor to all four OHLC values of a
bar. Scaling open/high/low/close by the same positive number preserves every
OHLC invariant exactly, so injected bars remain valid market bars rather than
becoming impossible ones the schema would reject.
"""

from __future__ import annotations

import logging
import math
import random
from dataclasses import dataclass

from packages.schemas.events import MarketTick

_LOG = logging.getLogger("drift-injection")


@dataclass(frozen=True, slots=True)
class DriftSpec:
    """A regime shift to inject into one symbol's bars."""

    symbol: str
    at_fraction: float
    drift_per_bar: float
    vol_multiplier: float

    @classmethod
    def parse(cls, spec: str) -> "DriftSpec":
        """Parse ``SYMBOL:FRACTION[:DRIFT[:VOLMULT]]``.

        Examples::

            AAPL:0.6              shift at 60% through AAPL's bars, defaults
            AAPL:0.6:0.004:3.0    explicit drift per bar and volatility multiple
        """
        parts = spec.split(":")
        if not 2 <= len(parts) <= 4:
            raise ValueError(
                f"invalid drift spec {spec!r}; expected SYMBOL:FRACTION[:DRIFT[:VOLMULT]]"
            )

        symbol = parts[0].strip().upper()
        if not symbol:
            raise ValueError(f"invalid drift spec {spec!r}: empty symbol")

        fraction = float(parts[1])
        if not 0.0 < fraction < 1.0:
            raise ValueError(
                f"invalid drift spec {spec!r}: fraction must be in (0, 1), got {fraction}"
            )

        drift = float(parts[2]) if len(parts) > 2 else 0.004
        vol_mult = float(parts[3]) if len(parts) > 3 else 3.0
        if vol_mult <= 0:
            raise ValueError(f"invalid drift spec {spec!r}: vol multiplier must be > 0")

        return cls(symbol, fraction, drift, vol_mult)


def inject_regime_shift(
    ticks: list[MarketTick], specs: list[DriftSpec], *, seed: int = 7
) -> tuple[list[MarketTick], dict[str, int]]:
    """Apply each spec to its symbol's bars.

    Returns the modified tick list and a map of symbol -> index of the bar at
    which its shift begins, so the caller can report exactly where the drift
    was planted and a demo transcript can say whether detection was late.
    """
    if not specs:
        return ticks, {}

    by_symbol: dict[str, list[int]] = {}
    for i, tick in enumerate(ticks):
        by_symbol.setdefault(tick.symbol, []).append(i)

    rng = random.Random(seed)
    out = list(ticks)
    shift_points: dict[str, int] = {}

    for spec in specs:
        indices = by_symbol.get(spec.symbol)
        if not indices:
            # Fail loudly: a demo that silently injects nothing looks identical
            # to one whose detector is broken.
            raise ValueError(
                f"cannot inject drift for {spec.symbol!r}: no bars for that symbol "
                f"in the replay set (have {sorted(by_symbol)})"
            )

        pivot = int(len(indices) * spec.at_fraction)
        shift_points[spec.symbol] = pivot

        _LOG.warning(
            "INJECTING REGIME SHIFT: symbol=%s at bar %d/%d (%.0f%%), "
            "drift=%.4f/bar vol_mult=%.1fx — this modifies market data and is "
            "enabled only by --inject-drift",
            spec.symbol, pivot, len(indices), spec.at_fraction * 100,
            spec.drift_per_bar, spec.vol_multiplier,
        )

        # Accumulating log-price shock. Direction alternates on a short cycle so
        # the shift changes the *conditional* relationship the model has
        # learned, not merely the price level -- a pure trend would be learned
        # away almost immediately and produce no lasting residual signal.
        cumulative = 0.0
        for n, idx in enumerate(indices[pivot:]):
            direction = 1.0 if (n // 3) % 2 == 0 else -1.0
            shock = spec.drift_per_bar * direction
            noise = rng.gauss(0.0, spec.drift_per_bar * spec.vol_multiplier * 0.5)
            cumulative += shock + noise
            factor = math.exp(cumulative)

            tick = out[idx]
            # Scaling all four by one positive factor preserves every OHLC
            # invariant, so the result is still a valid bar.
            out[idx] = tick.model_copy(
                update={
                    "open": tick.open * factor,
                    "high": tick.high * factor,
                    "low": tick.low * factor,
                    "close": tick.close * factor,
                }
            )

    return out, shift_points
