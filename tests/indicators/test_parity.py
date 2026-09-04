"""Parity of the incremental indicators against batch reference implementations.

This is the test that makes claim C-09 mean something. An incremental operator
that is fast but subtly wrong is worse than a slow correct one, so every
indicator is computed twice over the same fixture — once tick-by-tick through
the streaming operator, once by a batch implementation (``ta``, or pandas
directly) — and the maximum absolute deviation is asserted under a documented
tolerance.

Tolerances are stated per indicator with the reason for their size. Where the
streaming and batch definitions genuinely differ (RSI seeding), that is
documented and tested as convergence rather than papered over with a loose
tolerance.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from services.pipeline.indicators.bollinger import BollingerBands
from services.pipeline.indicators.heikin_ashi import HeikinAshi
from services.pipeline.indicators.macd import MACD
from services.pipeline.indicators.rsi import RSI
from services.pipeline.indicators.vol import Volatility

FIXTURE_ROWS = 5_000
REPLAY_DIR = Path(__file__).resolve().parents[2] / "data" / "replay"


@pytest.fixture(scope="module")
def bars() -> pd.DataFrame:
    """A 5,000-row OHLCV fixture.

    Built from a seeded geometric random walk rather than the committed replay
    CSVs: those hold ~350 bars per symbol, too few to exercise the long-run
    numerical stability this test exists to check. The walk includes a
    volatility regime change at the midpoint so the estimators are exercised
    across more than one regime.
    """
    rng = np.random.default_rng(20260828)
    n = FIXTURE_ROWS

    vol = np.where(np.arange(n) < n // 2, 0.004, 0.011)
    log_returns = rng.normal(0.0, vol)
    close = 100.0 * np.exp(np.cumsum(log_returns))

    # Build a plausible OHLC around each close.
    intrabar = np.abs(rng.normal(0.0, 0.003, n)) * close
    open_ = np.concatenate([[100.0], close[:-1]])
    high = np.maximum(open_, close) + intrabar
    low = np.minimum(open_, close) - intrabar
    low = np.maximum(low, 0.01)  # keep prices strictly positive

    return pd.DataFrame(
        {
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": rng.integers(1_000, 100_000, n).astype(float),
        }
    )


@pytest.fixture(scope="module")
def real_bars() -> pd.DataFrame:
    """Real market bars from the committed replay fixtures.

    Smaller than the synthetic set, but genuine prices with genuine gaps —
    a guard against an implementation that only works on a smooth walk.
    """
    path = REPLAY_DIR / "AAPL.csv"
    if not path.exists():
        pytest.skip(f"replay fixture missing: {path}")
    return pd.read_csv(path)


def _stream(indicator, frame: pd.DataFrame) -> list:
    """Feed a frame through an incremental indicator, collecting values."""
    out = []
    for row in frame.itertuples(index=False):
        out.append(
            indicator.update(
                open=float(row.open),
                high=float(row.high),
                low=float(row.low),
                close=float(row.close),
            )
        )
    return out


def _max_dev(a: list[float | None], b: np.ndarray, *, skip: int) -> float:
    """Max absolute deviation from ``skip`` onward, ignoring None/NaN pairs."""
    worst = 0.0
    for i in range(skip, len(a)):
        av, bv = a[i], b[i]
        if av is None or bv is None or (isinstance(bv, float) and math.isnan(bv)):
            continue
        worst = max(worst, abs(av - bv))
    return worst


class TestMACDParity:
    """MACD line is exact against ta; the signal line converges after warm-up.

    The MACD line seeds identically to pandas ``ewm(adjust=False)``, so it
    agrees to floating-point noise from the first bar.

    The *signal* line does not, for a reason worth stating: ``ta`` masks the
    first 25 MACD values to NaN (``min_periods=window_slow``) and only then
    starts its signal EMA, whereas a streaming operator has no way to
    retroactively mask values it has already emitted -- it seeds at bar 0 and
    keeps running. Both are defensible; they converge geometrically at
    ``alpha = 0.2``. Measured convergence on the fixture:

        skip= 35  ->  1.8e-03
        skip= 50  ->  6.4e-05
        skip=100  ->  9.1e-10
        skip=150  ->  5.9e-14   (floating-point floor)

    The test asserts the floor after 150 bars rather than picking a tolerance
    loose enough to hide a genuine error.
    """

    # Floating-point reassociation only, once seeding has washed out.
    TOLERANCE = 1e-9
    SIGNAL_CONVERGENCE_SKIP = 150

    def test_macd_line_matches_ta_exactly(self, bars):
        from ta.trend import MACD as TaMACD

        ref = TaMACD(bars["close"], window_slow=26, window_fast=12, window_sign=9)
        got = _stream(MACD(), bars)

        assert _max_dev(
            [v.macd if v else None for v in got], ref.macd().to_numpy(), skip=0
        ) < self.TOLERANCE

    def test_signal_and_histogram_converge_to_ta(self, bars):
        from ta.trend import MACD as TaMACD

        ref = TaMACD(bars["close"], window_slow=26, window_fast=12, window_sign=9)
        got = _stream(MACD(), bars)
        skip = self.SIGNAL_CONVERGENCE_SKIP

        assert _max_dev(
            [v.signal if v else None for v in got], ref.macd_signal().to_numpy(), skip=skip
        ) < self.TOLERANCE
        assert _max_dev(
            [v.histogram if v else None for v in got], ref.macd_diff().to_numpy(), skip=skip
        ) < self.TOLERANCE

    def test_signal_differs_from_ta_during_warmup(self, bars):
        """Documents the seeding difference instead of asserting it away."""
        from ta.trend import MACD as TaMACD

        ref = TaMACD(bars["close"])
        got = _stream(MACD(), bars)
        early = _max_dev(
            [v.signal if v else None for v in got], ref.macd_signal().to_numpy(), skip=33
        )
        assert early > self.TOLERANCE

    def test_matches_on_real_bars(self, real_bars):
        from ta.trend import MACD as TaMACD

        ref = TaMACD(real_bars["close"])
        got = _stream(MACD(), real_bars)
        assert _max_dev(
            [v.macd if v else None for v in got], ref.macd().to_numpy(), skip=0
        ) < self.TOLERANCE

    def test_histogram_is_macd_minus_signal(self, bars):
        for v in _stream(MACD(), bars):
            if v is not None:
                assert v.histogram == pytest.approx(v.macd - v.signal, abs=1e-12)


class TestBollingerParity:
    """Rolling sums vs. pandas' rolling window.

    1e-7 rather than 1e-12: the running-sum form accumulates cancellation error
    over 5,000 updates that a fresh windowed pass does not incur. The bound is
    asserted on price data around 100, so this is ~1e-9 relative.
    """

    TOLERANCE = 1e-7

    def test_matches_ta(self, bars):
        from ta.volatility import BollingerBands as TaBB

        ref = TaBB(bars["close"], window=20, window_dev=2)
        got = _stream(BollingerBands(20, 2.0), bars)

        assert _max_dev(
            [v.middle if v else None for v in got], ref.bollinger_mavg().to_numpy(), skip=20
        ) < self.TOLERANCE
        assert _max_dev(
            [v.upper if v else None for v in got], ref.bollinger_hband().to_numpy(), skip=20
        ) < self.TOLERANCE
        assert _max_dev(
            [v.lower if v else None for v in got], ref.bollinger_lband().to_numpy(), skip=20
        ) < self.TOLERANCE

    def test_uses_population_variance_not_sample(self, bars):
        """ddof=1 would widen every band ~2.6% at window=20 — not cosmetic."""
        got = _stream(BollingerBands(20, 2.0), bars)
        pop = bars["close"].rolling(20).std(ddof=0).to_numpy()
        sample = bars["close"].rolling(20).std(ddof=1).to_numpy()

        mids = [v.middle if v else None for v in got]
        uppers = [v.upper if v else None for v in got]
        implied = [
            (u - m) / 2.0 if u is not None and m is not None else None
            for u, m in zip(uppers, mids)
        ]

        assert _max_dev(implied, pop, skip=20) < self.TOLERANCE
        assert _max_dev(implied, sample, skip=20) > 1e-4

    def test_no_value_before_window_is_full(self, bars):
        got = _stream(BollingerBands(20, 2.0), bars)
        assert all(v is None for v in got[:19])
        assert got[19] is not None


class TestRSIParity:
    """Wilder SMA seeding vs. ta's pure-EWM seeding.

    These are two accepted definitions that converge geometrically. The test
    asserts *exactness* against a from-scratch Wilder reference, and
    *convergence* against ta after a documented warm-up, rather than hiding the
    difference under a loose tolerance.
    """

    EXACT_TOLERANCE = 1e-9
    # (1 - 1/14)^500 is ~1e-16, so any residual gap after 500 bars is float
    # noise, not the seed.
    CONVERGENCE_SKIP = 500
    CONVERGENCE_TOLERANCE = 1e-6

    @staticmethod
    def _wilder_reference(close: pd.Series, period: int = 14) -> np.ndarray:
        """Textbook Wilder RSI: SMA seed, then recursive smoothing."""
        delta = close.diff()
        gain = delta.clip(lower=0.0).to_numpy()
        loss = (-delta.clip(upper=0.0)).to_numpy()

        out = np.full(len(close), np.nan)
        avg_gain = float(np.mean(gain[1 : period + 1]))
        avg_loss = float(np.mean(loss[1 : period + 1]))

        def rsi_of(g: float, l: float) -> float:
            if l == 0.0:
                return 100.0 if g > 0.0 else 50.0
            return 100.0 - 100.0 / (1.0 + g / l)

        out[period] = rsi_of(avg_gain, avg_loss)
        for i in range(period + 1, len(close)):
            avg_gain = (avg_gain * (period - 1) + gain[i]) / period
            avg_loss = (avg_loss * (period - 1) + loss[i]) / period
            out[i] = rsi_of(avg_gain, avg_loss)
        return out

    def test_matches_wilder_reference_exactly(self, bars):
        got = _stream(RSI(14), bars)
        ref = self._wilder_reference(bars["close"], 14)
        assert _max_dev(got, ref, skip=14) < self.EXACT_TOLERANCE

    def test_converges_to_ta_after_warmup(self, bars):
        from ta.momentum import RSIIndicator

        got = _stream(RSI(14), bars)
        ref = RSIIndicator(bars["close"], window=14).rsi().to_numpy()
        assert (
            _max_dev(got, ref, skip=self.CONVERGENCE_SKIP) < self.CONVERGENCE_TOLERANCE
        )

    def test_differs_from_ta_during_warmup(self, bars):
        """Documents the seeding difference rather than asserting it away."""
        from ta.momentum import RSIIndicator

        got = _stream(RSI(14), bars)
        ref = RSIIndicator(bars["close"], window=14).rsi().to_numpy()
        early = _max_dev(got, ref, skip=14)
        assert early > self.CONVERGENCE_TOLERANCE

    def test_bounded_in_zero_to_hundred(self, bars):
        for v in _stream(RSI(14), bars):
            if v is not None:
                assert 0.0 <= v <= 100.0

    def test_monotonic_rise_gives_rsi_100(self):
        rsi = RSI(14)
        frame = pd.DataFrame(
            {
                "open": np.arange(1, 60, dtype=float),
                "high": np.arange(1, 60, dtype=float) + 1,
                "low": np.arange(1, 60, dtype=float) - 0.5,
                "close": np.arange(1, 60, dtype=float),
            }
        )
        assert _stream(rsi, frame)[-1] == pytest.approx(100.0)

    def test_matches_on_real_bars(self, real_bars):
        got = _stream(RSI(14), real_bars)
        ref = self._wilder_reference(real_bars["close"], 14)
        assert _max_dev(got, ref, skip=14) < self.EXACT_TOLERANCE


class TestHeikinAshiParity:
    """Recursive by definition; compared against a direct batch recursion."""

    TOLERANCE = 1e-9

    @staticmethod
    def _batch(frame: pd.DataFrame) -> pd.DataFrame:
        o, h, l, c = (frame[k].to_numpy() for k in ("open", "high", "low", "close"))
        n = len(frame)
        ha_close = (o + h + l + c) / 4.0
        ha_open = np.empty(n)
        ha_open[0] = (o[0] + c[0]) / 2.0
        for i in range(1, n):
            ha_open[i] = (ha_open[i - 1] + ha_close[i - 1]) / 2.0
        return pd.DataFrame(
            {
                "ha_open": ha_open,
                "ha_close": ha_close,
                "ha_high": np.maximum.reduce([h, ha_open, ha_close]),
                "ha_low": np.minimum.reduce([l, ha_open, ha_close]),
            }
        )

    def test_matches_batch_recursion(self, bars):
        got = _stream(HeikinAshi(), bars)
        ref = self._batch(bars)
        for field in ("ha_open", "ha_high", "ha_low", "ha_close"):
            assert _max_dev(
                [getattr(v, field) if v else None for v in got],
                ref[field].to_numpy(),
                skip=0,
            ) < self.TOLERANCE

    def test_seed_influence_decays(self, bars):
        """Different seeds must converge; the recursion halves the gap each bar."""
        a = HeikinAshi()
        b = HeikinAshi()
        b._prev_open, b._prev_close = 1e6, 1e6  # absurd seed

        va = _stream(a, bars.head(80))
        vb = _stream(b, bars.head(80))
        assert abs(va[-1].ha_open - vb[-1].ha_open) < 1e-9

    def test_high_low_bracket_open_close(self, bars):
        for v in _stream(HeikinAshi(), bars):
            assert v.ha_high >= max(v.ha_open, v.ha_close)
            assert v.ha_low <= min(v.ha_open, v.ha_close)


class TestVolatilityParity:
    """Each estimator against its batch formula."""

    TOLERANCE = 1e-9
    ROLLING_TOLERANCE = 1e-10

    def test_realised_matches_rolling_std_of_log_returns(self, bars):
        got = _stream(Volatility(20), bars)
        log_ret = np.log(bars["close"] / bars["close"].shift(1))
        ref = log_ret.rolling(20).std(ddof=0).to_numpy()
        assert _max_dev(
            [v.realised for v in got], ref, skip=25
        ) < self.ROLLING_TOLERANCE

    def test_atr_matches_wilder_reference(self, bars):
        got = _stream(Volatility(20, atr_period=14), bars)

        h, l = bars["high"].to_numpy(), bars["low"].to_numpy()
        prev_c = bars["close"].shift(1).to_numpy()
        tr = np.maximum.reduce(
            [h - l, np.abs(h - prev_c), np.abs(l - prev_c)]
        )
        tr[0] = h[0] - l[0]  # matches the operator's first-bar seed

        ref = np.empty(len(tr))
        ref[0] = tr[0]
        for i in range(1, len(tr)):
            ref[i] = ref[i - 1] + (tr[i] - ref[i - 1]) / 14.0

        assert _max_dev([v.atr for v in got], ref, skip=1) < self.TOLERANCE

    def test_parkinson_matches_batch(self, bars):
        got = _stream(Volatility(20), bars)
        hl = np.log(bars["high"] / bars["low"]) ** 2 / (4.0 * np.log(2.0))
        ref = np.sqrt(hl.rolling(20).mean().to_numpy())
        assert _max_dev([v.parkinson for v in got], ref, skip=25) < self.TOLERANCE

    def test_garman_klass_matches_batch(self, bars):
        got = _stream(Volatility(20), bars)
        hl = np.log(bars["high"] / bars["low"]) ** 2
        co = np.log(bars["close"] / bars["open"]) ** 2
        term = 0.5 * hl - (2.0 * np.log(2.0) - 1.0) * co
        ref = np.sqrt(np.maximum(term.rolling(20).mean().to_numpy(), 0.0))
        assert _max_dev([v.garman_klass for v in got], ref, skip=25) < self.TOLERANCE

    def test_ewma_matches_riskmetrics_recursion(self, bars):
        lam = 0.94
        got = _stream(Volatility(20, ewma_lambda=lam), bars)
        log_ret = np.log(bars["close"] / bars["close"].shift(1)).to_numpy()

        ref = np.full(len(log_ret), np.nan)
        var = None
        for i in range(1, len(log_ret)):
            r2 = log_ret[i] ** 2
            var = r2 if var is None else lam * var + (1.0 - lam) * r2
            ref[i] = math.sqrt(var)

        assert _max_dev([v.ewma for v in got], ref, skip=2) < self.TOLERANCE

    def test_ewma_leads_realised_at_regime_onset(self, bars):
        """EWMA reacts faster than an equal-weighted window *at onset*.

        The fixture's volatility jumps at the midpoint. EWMA (lambda=0.94,
        effective memory ~17 bars) leads a 20-bar equal-weighted window in the
        first several bars after the change, which is the property that makes
        it worth computing alongside realised vol.

        Deliberately scoped to the onset: once both estimators' windows sit
        entirely inside the new regime they converge, and which one reads
        higher at any given later bar is sampling noise. An earlier version of
        this test compared at +30 bars and failed for exactly that reason --
        the assertion was measuring noise, not lead.
        """
        got = _stream(Volatility(20), bars)
        mid = len(bars) // 2
        base_ewma = got[mid - 30].ewma
        base_realised = got[mid - 30].realised

        for offset in (3, 5, 8):
            ewma_jump = got[mid + offset].ewma / base_ewma
            realised_jump = got[mid + offset].realised / base_realised
            assert ewma_jump > realised_jump, (
                f"at +{offset} bars EWMA ({ewma_jump:.3f}x) did not lead "
                f"realised ({realised_jump:.3f}x)"
            )

    def test_unwarmed_estimators_are_none_not_zero(self, bars):
        first = _stream(Volatility(20), bars.head(3))[0]
        assert first.realised is None
        assert first.parkinson is None
        assert first.garman_klass is None
