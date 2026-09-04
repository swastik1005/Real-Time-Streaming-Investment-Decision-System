"""Tests for the KL/KS statistics and the sliding-window drift detector.

Claims C-14 through C-17. Three fixture families, as the acceptance criteria
require: an injected mean shift, an injected variance shift, and a no-drift
control. The control is the important one — a detector that fires on everything
has perfect sensitivity and is useless.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from packages.schemas.alerts import Severity
from services.ml.drift.kl import kl_divergence
from services.ml.drift.ks import ks_test
from services.ml.drift.sliding_window_detector import (
    DetectorConfig,
    SlidingWindowDetector,
)

BASE = datetime(2026, 8, 28, 13, 30, tzinfo=timezone.utc)


def drive(
    detector: SlidingWindowDetector, values: list[float], *, start: int = 0
) -> list:
    """Feed a residual series through a detector, collecting outcomes."""
    out = []
    for i, v in enumerate(values):
        out.append(
            detector.update(v, event_ts=BASE + timedelta(seconds=(start + i) * 60))
        )
    return out


# --------------------------------------------------------------------------- #
# KL divergence
# --------------------------------------------------------------------------- #


class TestKLDivergence:
    def test_identical_samples_give_near_zero(self):
        rng = np.random.default_rng(1)
        a = rng.normal(0, 1, 2_000)
        assert kl_divergence(a, a).divergence < 1e-6

    def test_same_distribution_different_draws_stays_small(self):
        rng = np.random.default_rng(2)
        r = kl_divergence(rng.normal(0, 1, 1_000), rng.normal(0, 1, 1_000))
        assert r.divergence < 0.15

    def test_mean_shift_raises_divergence(self):
        rng = np.random.default_rng(3)
        base = kl_divergence(rng.normal(0, 1, 1_000), rng.normal(0, 1, 1_000)).divergence
        shifted = kl_divergence(
            rng.normal(0, 1, 1_000), rng.normal(2.0, 1, 1_000)
        ).divergence
        assert shifted > base * 5

    def test_variance_shift_raises_divergence(self):
        rng = np.random.default_rng(4)
        base = kl_divergence(rng.normal(0, 1, 1_000), rng.normal(0, 1, 1_000)).divergence
        widened = kl_divergence(
            rng.normal(0, 1, 1_000), rng.normal(0, 3.0, 1_000)
        ).divergence
        assert widened > base * 5

    def test_divergence_grows_with_shift_magnitude(self):
        rng = np.random.default_rng(5)
        ref = rng.normal(0, 1, 2_000)
        divs = [
            kl_divergence(ref, rng.normal(delta, 1, 2_000)).divergence
            for delta in (0.5, 1.0, 2.0, 3.0)
        ]
        assert divs == sorted(divs)

    def test_smoothing_prevents_infinity_on_disjoint_support(self):
        """Unsmoothed KL returns inf here; every threshold then degenerates."""
        r = kl_divergence([0.0] * 300, [100.0] * 300)
        assert math.isfinite(r.divergence)
        assert r.divergence > 0

    def test_is_never_negative(self):
        rng = np.random.default_rng(6)
        for _ in range(20):
            r = kl_divergence(rng.normal(0, 1, 200), rng.normal(0, 1, 200))
            assert r.divergence >= 0.0

    def test_constant_identical_windows_are_zero_not_an_error(self):
        assert kl_divergence([1.0] * 100, [1.0] * 100).divergence == 0.0

    def test_asymmetry_is_real(self):
        """KL is directional; documenting it via test so a refactor cannot flip it."""
        rng = np.random.default_rng(7)
        a, b = rng.normal(0, 1, 2_000), rng.normal(0, 4, 2_000)
        assert kl_divergence(a, b).divergence != pytest.approx(
            kl_divergence(b, a).divergence, rel=0.05
        )

    @pytest.mark.parametrize(
        "kwargs, match",
        [
            ({"bins": 1}, "bins"),
            ({"alpha": 0.0}, "alpha"),
            ({"alpha": -1.0}, "alpha"),
        ],
    )
    def test_rejects_bad_parameters(self, kwargs, match):
        with pytest.raises(ValueError, match=match):
            kl_divergence([1.0, 2.0], [1.0, 2.0], **kwargs)

    def test_rejects_empty_window(self):
        with pytest.raises(ValueError, match="non-empty"):
            kl_divergence([], [1.0])

    def test_rejects_non_finite_values(self):
        with pytest.raises(ValueError, match="finite"):
            kl_divergence([1.0, float("nan")], [1.0, 2.0])


# --------------------------------------------------------------------------- #
# KS test
# --------------------------------------------------------------------------- #


class TestKSTest:
    def test_same_distribution_is_not_significant(self):
        rng = np.random.default_rng(11)
        r = ks_test(rng.normal(0, 1, 300), rng.normal(0, 1, 300))
        assert not r.triggers

    def test_large_shift_triggers(self):
        rng = np.random.default_rng(12)
        r = ks_test(rng.normal(0, 1, 300), rng.normal(2.0, 1, 300))
        assert r.is_significant and r.is_material and r.triggers

    def test_effect_size_floor_blocks_significant_but_trivial_differences(self):
        """The point of the floor: big n makes tiny differences significant."""
        rng = np.random.default_rng(13)
        a = rng.normal(0, 1, 20_000)
        b = rng.normal(0.05, 1, 20_000)  # a difference nobody should act on

        # alpha pinned loose deliberately: this test isolates the *effect-size*
        # floor, so significance must not be the thing that blocks the trigger.
        # The shipped default (1e-4) is calibrated for repeated testing and is
        # exercised separately in TestThresholdCalibration.
        r = ks_test(a, b, alpha=0.01, min_effect_size=0.15)
        assert r.is_significant, "expected significance at this sample size"
        assert not r.is_material
        assert not r.triggers, "p-value alone must not fire an alert"

    def test_zero_effect_floor_would_fire_on_that_same_case(self):
        """Confirms the previous test is exercising the floor, not luck."""
        rng = np.random.default_rng(13)
        a = rng.normal(0, 1, 20_000)
        b = rng.normal(0.05, 1, 20_000)
        assert ks_test(a, b, alpha=0.01, min_effect_size=0.0).triggers

    def test_statistic_is_bounded(self):
        rng = np.random.default_rng(14)
        r = ks_test(rng.normal(0, 1, 200), rng.normal(50, 1, 200))
        assert 0.0 <= r.statistic <= 1.0

    @pytest.mark.parametrize(
        "kwargs, match",
        [
            ({"alpha": 0.0}, "alpha"),
            ({"alpha": 1.0}, "alpha"),
            ({"min_effect_size": 1.0}, "min_effect_size"),
            ({"min_effect_size": -0.1}, "min_effect_size"),
        ],
    )
    def test_rejects_bad_parameters(self, kwargs, match):
        with pytest.raises(ValueError, match=match):
            ks_test([1.0, 2.0, 3.0], [1.0, 2.0, 3.0], **kwargs)

    def test_rejects_empty_window(self):
        with pytest.raises(ValueError, match="non-empty"):
            ks_test([], [1.0])


# --------------------------------------------------------------------------- #
# Detector
# --------------------------------------------------------------------------- #


class TestReadiness:
    def test_not_ready_until_both_windows_are_full(self):
        d = SlidingWindowDetector("AAPL", DetectorConfig(window_size=50))
        rng = np.random.default_rng(21)

        outcomes = drive(d, list(rng.normal(0, 1, 99)))
        assert all(not o.tested for o in outcomes)
        assert not d.is_ready

        drive(d, list(rng.normal(0, 1, 1)), start=99)
        assert d.is_ready

    def test_default_window_size_matches_the_report(self):
        """Report section 5.3 states a 300-tick window."""
        assert DetectorConfig().window_size == 300
        assert SlidingWindowDetector("AAPL").required == 600

    def test_progress_message_is_an_instruction_not_a_blank(self):
        d = SlidingWindowDetector("AAPL", DetectorConfig(window_size=300))
        drive(d, [0.1] * 118)
        msg = d.progress_message()
        assert "118/600" in msg and "AAPL" in msg

    def test_state_is_bounded_by_the_windows(self):
        d = SlidingWindowDetector("AAPL", DetectorConfig(window_size=50))
        rng = np.random.default_rng(22)
        drive(d, list(rng.normal(0, 1, 5_000)))
        assert d.buffered == 100

    def test_rejects_naive_timestamp(self):
        d = SlidingWindowDetector("AAPL")
        with pytest.raises(ValueError, match="timezone-aware"):
            d.update(0.1, event_ts=datetime(2026, 1, 1))


class TestDetection:
    """Mean shift, variance shift, and a no-drift control."""

    WINDOW = 100

    def _detector(self, **overrides) -> SlidingWindowDetector:
        cfg = DetectorConfig(window_size=self.WINDOW, cooldown_ticks=0, **overrides)
        return SlidingWindowDetector("TEST", cfg)

    def test_detects_mean_shift(self):
        rng = np.random.default_rng(31)
        series = list(rng.normal(0, 1, 400)) + list(rng.normal(2.5, 1, 400))
        outcomes = drive(self._detector(), series)
        assert any(o.fired for o in outcomes)

    def test_detects_variance_shift(self):
        rng = np.random.default_rng(32)
        series = list(rng.normal(0, 1, 400)) + list(rng.normal(0, 4.0, 400))
        outcomes = drive(self._detector(), series)
        assert any(o.fired for o in outcomes)

    def test_no_drift_control_stays_quiet(self):
        """The test that makes sensitivity meaningful."""
        rng = np.random.default_rng(33)
        outcomes = drive(self._detector(), list(rng.normal(0, 1, 2_000)))

        tested = [o for o in outcomes if o.tested]
        fired = [o for o in outcomes if o.fired]
        assert tested, "detector never ran"
        rate = len(fired) / len(tested)
        assert rate < 0.05, f"false-positive rate {rate:.1%} on a stationary series"

    def test_statistics_are_reported_even_when_no_alert_fires(self):
        """The dashboard charts KL continuously, not only on alerts."""
        rng = np.random.default_rng(34)
        outcomes = drive(self._detector(), list(rng.normal(0, 1, 400)))
        tested = [o for o in outcomes if o.tested]
        assert tested
        assert all(o.kl is not None and o.ks is not None for o in tested)

    def test_alert_carries_its_evidence(self):
        rng = np.random.default_rng(35)
        series = list(rng.normal(0, 1, 300)) + list(rng.normal(3.0, 1, 300))
        fired = [o for o in drive(self._detector(), series) if o.fired]

        assert fired
        alert = fired[0].alert
        assert alert.kl > 0
        assert 0.0 <= alert.ks_stat <= 1.0
        assert alert.window.size == self.WINDOW
        assert len(alert.residual_snapshot) == self.WINDOW
        assert alert.window.end > alert.window.start
        assert alert.model_version == "hat-v1"

    def test_severity_scales_with_shift_magnitude(self):
        rng = np.random.default_rng(36)

        def peak_severity(delta: float) -> Severity:
            series = list(rng.normal(0, 1, 400)) + list(rng.normal(delta, 1, 400))
            fired = [o for o in drive(self._detector(), series) if o.fired]
            assert fired, f"no alert at delta={delta}"
            return max((o.alert.severity for o in fired), key=lambda s: s.rank)

        # Both magnitudes must clear the calibrated threshold at window=100, so
        # the comparison is between two alerts rather than an alert and a
        # non-event.
        assert peak_severity(6.0).rank >= peak_severity(1.5).rank


class TestDebounce:
    """One regime shift must be one alert, not three hundred."""

    def test_cooldown_collapses_an_episode(self):
        rng = np.random.default_rng(41)
        series = list(rng.normal(0, 1, 300)) + list(rng.normal(3.0, 1, 600))

        cfg = DetectorConfig(window_size=100, cooldown_ticks=300)
        fired = [o for o in drive(SlidingWindowDetector("T", cfg), series) if o.fired]
        assert 1 <= len(fired) <= 3

    def test_without_cooldown_the_same_episode_alerts_repeatedly(self):
        """Confirms the previous test measures the cooldown, not luck."""
        rng = np.random.default_rng(41)
        series = list(rng.normal(0, 1, 300)) + list(rng.normal(3.0, 1, 600))

        cfg = DetectorConfig(window_size=100, cooldown_ticks=0)
        fired = [o for o in drive(SlidingWindowDetector("T", cfg), series) if o.fired]
        assert len(fired) > 10

    def test_suppressed_outcomes_are_reported_not_hidden(self):
        rng = np.random.default_rng(42)
        series = list(rng.normal(0, 1, 300)) + list(rng.normal(3.0, 1, 600))

        cfg = DetectorConfig(window_size=100, cooldown_ticks=500)
        outcomes = drive(SlidingWindowDetector("T", cfg), series)
        assert any(o.suppressed_by_cooldown for o in outcomes)

    def test_reset_cooldown_allows_immediate_realert(self):
        rng = np.random.default_rng(43)
        cfg = DetectorConfig(window_size=100, cooldown_ticks=10_000)
        d = SlidingWindowDetector("T", cfg)

        series = list(rng.normal(0, 1, 300)) + list(rng.normal(3.0, 1, 300))
        first = [o for o in drive(d, series) if o.fired]
        assert first

        d.reset_cooldown()
        more = [o for o in drive(d, list(rng.normal(6.0, 1, 300)), start=600) if o.fired]
        assert more


class TestConfigValidation:
    @pytest.mark.parametrize(
        "kwargs, match",
        [
            ({"window_size": 1}, "window_size"),
            ({"kl_threshold": 0.0}, "kl_threshold"),
            ({"cooldown_ticks": -1}, "cooldown_ticks"),
        ],
    )
    def test_rejects_bad_config(self, kwargs, match):
        with pytest.raises(ValueError, match=match):
            DetectorConfig(**kwargs)


class TestThresholdCalibration:
    """The KL threshold must adapt to window size and bin count.

    Regression guard for a real defect: a hard-coded `kl_threshold = 0.10`
    produced a 99.9% false-positive rate on a stationary series at window=100,
    because 0.10 sits near the *median* of the null KL distribution at that
    configuration. A fixed threshold cannot be correct across configurations.
    """

    def test_threshold_falls_as_window_grows(self):
        from services.ml.drift.kl import kl_threshold_for

        thresholds = [kl_threshold_for(n) for n in (100, 300, 500, 1000)]
        assert thresholds == sorted(thresholds, reverse=True)

    def test_threshold_rises_with_bin_count(self):
        from services.ml.drift.kl import kl_threshold_for

        thresholds = [kl_threshold_for(300, bins=b) for b in (10, 20, 30, 50)]
        assert thresholds == sorted(thresholds)

    def test_threshold_rises_as_target_fpr_tightens(self):
        from services.ml.drift.kl import kl_threshold_for

        loose = kl_threshold_for(300, false_positive_rate=0.10)
        tight = kl_threshold_for(300, false_positive_rate=0.001)
        assert tight > loose

    def test_calibrated_threshold_exceeds_the_null_median(self):
        """The defect in one assertion: a threshold under the null median fires
        on more than half of all stationary windows."""
        from services.ml.drift.kl import kl_divergence, kl_threshold_for

        rng = np.random.default_rng(51)
        for window in (100, 300):
            null = [
                kl_divergence(rng.normal(0, 1, window), rng.normal(0, 1, window)).divergence
                for _ in range(150)
            ]
            assert kl_threshold_for(window) > float(np.percentile(null, 95))

    def test_config_derives_threshold_when_not_given(self):
        cfg = DetectorConfig(window_size=300, kl_bins=30)
        assert cfg.effective_kl_threshold > 0
        assert cfg.effective_kl_threshold == pytest.approx(
            __import__(
                "services.ml.drift.kl", fromlist=["kl_threshold_for"]
            ).kl_threshold_for(300, bins=30, false_positive_rate=0.01)
        )

    def test_explicit_threshold_overrides_calibration(self):
        cfg = DetectorConfig(window_size=300, kl_threshold=0.42)
        assert cfg.effective_kl_threshold == 0.42

    def test_ks_default_alpha_is_calibrated_for_repeated_testing(self):
        """0.01 is a per-test rate; this detector tests every tick."""
        from services.ml.drift.ks import DEFAULT_ALPHA

        assert DEFAULT_ALPHA <= 1e-4, (
            "a conventional per-test alpha compounds across overlapping windows; "
            "measured 42.5% per-trial false positives at alpha=1e-2"
        )
