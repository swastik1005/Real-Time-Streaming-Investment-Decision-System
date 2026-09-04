"""Incremental volatility estimators.

Report claim C-10 ("volatility features are derived on the fly"). All O(1) per
tick.

Five estimators, deliberately not interchangeable:

* **Realised volatility** — rolling standard deviation of log returns. Uses
  close prices only, so it ignores everything that happened inside the bar.
* **EWMA volatility** — exponentially weighted, the RiskMetrics form. Reacts
  faster to a regime change than an equal-weighted window.
* **ATR** — Wilder's Average True Range. A *range* measure in price units, not
  a return dispersion; it is not comparable to the others and is kept in price
  units rather than annualised.
* **Parkinson** — uses the high/low range, roughly 5x more efficient than
  close-to-close for the same sample size, but assumes no drift and no jumps.
* **Garman–Klass** — uses the full OHLC, more efficient still, same caveats.

The range-based estimators exist because the pipeline already carries OHLC:
discarding the intrabar range and estimating volatility from closes alone
throws away most of the information in each bar.

Annualisation is *not* applied. It requires a bars-per-year constant that
depends on the bar interval and session length, and baking in a wrong constant
would silently scale every downstream risk number. Callers that need annualised
figures multiply by ``sqrt(periods_per_year)`` explicitly.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .base import EMA, Indicator, RollingMoments

DEFAULT_WINDOW = 20
DEFAULT_ATR_PERIOD = 14
DEFAULT_EWMA_LAMBDA = 0.94  # RiskMetrics daily decay factor


@dataclass(frozen=True, slots=True)
class VolatilityValue:
    """Volatility estimates for one bar.

    Every field is ``float | None``; an estimator that has not warmed up
    reports ``None`` rather than zero, since zero volatility is a meaningful
    (if rare) reading and must stay distinguishable from "not yet known".
    """

    realised: float | None
    ewma: float | None
    atr: float | None
    parkinson: float | None
    garman_klass: float | None


class Volatility(Indicator[VolatilityValue]):
    """Bundle of incremental volatility estimators over OHLC bars."""

    __slots__ = (
        "_window",
        "_atr_period",
        "_lambda",
        "_ret_moments",
        "_ewma_var",
        "_atr",
        "_park_moments",
        "_gk_moments",
        "_prev_close",
    )

    def __init__(
        self,
        window: int = DEFAULT_WINDOW,
        atr_period: int = DEFAULT_ATR_PERIOD,
        ewma_lambda: float = DEFAULT_EWMA_LAMBDA,
    ) -> None:
        super().__init__()
        if window < 2:
            raise ValueError(f"window must be >= 2, got {window}")
        if atr_period < 1:
            raise ValueError(f"atr_period must be >= 1, got {atr_period}")
        if not 0.0 < ewma_lambda < 1.0:
            raise ValueError(
                f"ewma_lambda must be in (0, 1), got {ewma_lambda}; "
                "1.0 would never update and 0.0 would discard all history"
            )
        self._window = window
        self._atr_period = atr_period
        self._lambda = ewma_lambda
        self._ret_moments = RollingMoments(window)
        self._ewma_var: float | None = None
        self._atr = EMA.wilder(atr_period)
        self._park_moments = RollingMoments(window)
        self._gk_moments = RollingMoments(window)
        self._prev_close: float | None = None

    @property
    def warmup_period(self) -> int:
        # One bar to establish a previous close, then `window` returns.
        return self._window + 1

    def _observe(
        self, *, open: float, high: float, low: float, close: float, **_: float
    ) -> None:
        # --- range-based estimators: available from the very first bar ---
        if low > 0.0 and high > 0.0:
            hl = math.log(high / low)
            # Parkinson: (1 / (4 ln2)) * mean(ln(H/L)^2)
            self._park_moments.push(hl * hl / (4.0 * math.log(2.0)))

            if open > 0.0 and close > 0.0:
                co = math.log(close / open)
                # Garman-Klass: 0.5*ln(H/L)^2 - (2ln2 - 1)*ln(C/O)^2
                self._gk_moments.push(
                    0.5 * hl * hl - (2.0 * math.log(2.0) - 1.0) * co * co
                )

        # --- return-based estimators: need a previous close ---
        if self._prev_close is not None and self._prev_close > 0.0 and close > 0.0:
            log_return = math.log(close / self._prev_close)
            self._ret_moments.push(log_return)

            # EWMA variance, RiskMetrics form. Seeded with the first squared
            # return rather than zero; a zero seed would bias the estimate
            # downward for many bars.
            r2 = log_return * log_return
            if self._ewma_var is None:
                self._ewma_var = r2
            else:
                self._ewma_var = self._lambda * self._ewma_var + (1.0 - self._lambda) * r2

            # True Range needs the previous close to capture overnight gaps;
            # the plain high-low range would miss them entirely.
            true_range = max(
                high - low,
                abs(high - self._prev_close),
                abs(low - self._prev_close),
            )
            self._atr.push(true_range)
        elif self._prev_close is None:
            # First bar: seed ATR with the bar range so it is not left unset
            # through the whole warm-up.
            self._atr.push(high - low)

        self._prev_close = close

    @property
    def value(self) -> VolatilityValue:
        return VolatilityValue(
            realised=self._ret_moments.std if self._ret_moments.full else None,
            ewma=math.sqrt(self._ewma_var) if self._ewma_var is not None else None,
            atr=self._atr.value,
            parkinson=(
                math.sqrt(max(self._park_moments.mean, 0.0))
                if self._park_moments.full
                else None
            ),
            garman_klass=(
                # GK can go negative on a single bar (it is an unbiased
                # estimator of variance, not a non-negative quantity); the
                # mean over the window is clamped before the square root.
                math.sqrt(max(self._gk_moments.mean, 0.0))
                if self._gk_moments.full
                else None
            ),
        )
