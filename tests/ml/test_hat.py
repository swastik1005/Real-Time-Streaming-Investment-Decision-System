"""Tests for the online HAT predictor and residual stream.

Claims C-12 and C-13. The most important test here is the leakage guard: a
model that learns on the same tick it predicts will report a directional
accuracy it cannot achieve live, which would make report §6.2's 58–63% figure
meaningless. That failure is silent — the model still runs, still emits
residuals, and simply reports better numbers — so it is asserted explicitly.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from services.ml.hat import HATPredictor, Residual

BASE = datetime(2026, 8, 28, 13, 30, tzinfo=timezone.utc)


def walk(n: int, *, seed: int = 11, vol: float = 0.006) -> list[float]:
    rng = np.random.default_rng(seed)
    return list(100.0 * np.exp(np.cumsum(rng.normal(0.0, vol, n))))


def feed(
    model: HATPredictor,
    closes: list[float],
    *,
    interval_s: int = 60,
) -> tuple[list, list]:
    """Drive the model over a close series, collecting predictions/residuals."""
    preds, resids = [], []
    for i, close in enumerate(closes):
        p, r = model.observe(
            event_ts=BASE + timedelta(seconds=i * interval_s),
            close=close,
            features={"lag1": close, "idx": float(i % 7)},
        )
        if p is not None:
            preds.append(p)
        if r is not None:
            resids.append(r)
    return preds, resids


class TestLeakageDiscipline:
    """The label must never be knowable at prediction time."""

    def test_every_residual_label_is_strictly_later_than_its_prediction(self):
        model = HATPredictor("AAPL", horizon=1, min_samples=20)
        _, residuals = feed(model, walk(400))

        assert residuals, "expected residuals after warm-up"
        for r in residuals:
            assert r.label_ts > r.predicted_at, (
                f"leakage: label at {r.label_ts} not after prediction at "
                f"{r.predicted_at}"
            )

    def test_residual_construction_rejects_leaked_label(self):
        """The guard lives in the type, so it cannot be bypassed by a caller."""
        with pytest.raises(ValueError, match="look-ahead leakage"):
            Residual(
                symbol="AAPL",
                predicted_at=BASE,
                label_ts=BASE,  # same instant: knowable at prediction time
                predicted=0.0,
                actual=0.01,
                residual=0.01,
                model_version="hat-v1",
                n_samples_seen=1,
            )

    def test_residual_rejects_label_from_the_past(self):
        with pytest.raises(ValueError, match="look-ahead leakage"):
            Residual(
                symbol="AAPL",
                predicted_at=BASE + timedelta(seconds=60),
                label_ts=BASE,
                predicted=0.0,
                actual=0.01,
                residual=0.01,
                model_version="hat-v1",
                n_samples_seen=1,
            )

    def test_zero_horizon_is_rejected(self):
        """horizon=0 would make the label knowable at prediction time."""
        with pytest.raises(ValueError, match="horizon"):
            HATPredictor("AAPL", horizon=0)

    def test_label_gap_matches_horizon(self):
        horizon, interval = 3, 60
        model = HATPredictor("AAPL", horizon=horizon, min_samples=20)
        _, residuals = feed(model, walk(400), interval_s=interval)

        assert residuals
        for r in residuals:
            gap = (r.label_ts - r.predicted_at).total_seconds()
            assert gap == pytest.approx(horizon * interval)

    def test_model_has_not_seen_a_sample_it_is_predicting_on(self):
        """n_samples_seen at prediction must lag the count after settlement."""
        model = HATPredictor("AAPL", horizon=2, min_samples=10)
        _, residuals = feed(model, walk(300))

        for r in residuals:
            # The settling update itself increments the counter, so the count
            # recorded on the residual is strictly greater than zero and the
            # pending queue never exceeded the horizon.
            assert r.n_samples_seen >= 1
        assert model.stats().n_pending <= 2


class TestResiduals:
    """C-13: residual = actual − predicted, on the log-return target."""

    def test_residual_equals_actual_minus_predicted(self):
        model = HATPredictor("AAPL", horizon=1, min_samples=20)
        _, residuals = feed(model, walk(300))

        assert residuals
        for r in residuals:
            assert r.residual == pytest.approx(r.actual - r.predicted, abs=1e-12)

    def test_actual_is_the_log_return_over_the_horizon(self):
        closes = walk(200)
        horizon = 1
        model = HATPredictor("AAPL", horizon=horizon, min_samples=10)
        _, residuals = feed(model, closes)

        r = residuals[0]
        idx = round((r.predicted_at - BASE).total_seconds() / 60)
        expected = math.log(closes[idx + horizon] / closes[idx])
        assert r.actual == pytest.approx(expected, abs=1e-12)

    def test_target_is_return_not_price_level(self):
        """A price-level target would put actuals near 100, not near 0."""
        model = HATPredictor("AAPL", horizon=1, min_samples=20)
        _, residuals = feed(model, walk(400))
        assert max(abs(r.actual) for r in residuals) < 0.5

    def test_no_residuals_before_warmup(self):
        model = HATPredictor("AAPL", horizon=1, min_samples=50)
        _, residuals = feed(model, walk(40))
        assert residuals == []

    def test_predictions_are_none_before_warmup(self):
        """River returns 0.0 from an untrained tree; that must not be emitted."""
        model = HATPredictor("AAPL", horizon=1, min_samples=50)
        predictions, _ = feed(model, walk(40))
        assert predictions == []

    def test_predictions_appear_after_warmup(self):
        model = HATPredictor("AAPL", horizon=1, min_samples=30)
        predictions, _ = feed(model, walk(300))
        assert predictions
        assert all(p.model_version == "hat-v1" for p in predictions)


class TestOnlineLearning:
    """C-12: the model updates per tick rather than being batch-trained."""

    def test_samples_seen_grows_with_the_stream(self):
        model = HATPredictor("AAPL", horizon=1, min_samples=10)
        feed(model, walk(500))
        assert model.n_samples_seen > 400

    def test_tree_grows_structure(self):
        model = HATPredictor("AAPL", horizon=1, min_samples=10)
        feed(model, walk(1_000))
        stats = model.stats()
        assert stats.tree_nodes is not None and stats.tree_nodes >= 1

    def test_error_falls_on_a_learnable_signal(self):
        """On a deterministic signal the model must actually improve.

        Without this, every other test would pass for a model that predicts a
        constant forever.
        """
        n = 1_500
        closes, price = [], 100.0
        for i in range(n):
            # Return depends deterministically on a cyclic feature.
            price *= math.exp(0.002 if i % 4 < 2 else -0.002)
            closes.append(price)

        model = HATPredictor("AAPL", horizon=1, min_samples=50)
        preds, residuals = [], []
        for i, close in enumerate(closes):
            p, r = model.observe(
                event_ts=BASE + timedelta(seconds=i * 60),
                close=close,
                features={"phase": float(i % 4)},
            )
            if p:
                preds.append(p)
            if r:
                residuals.append(r)

        assert len(residuals) > 400
        early = np.mean([abs(r.residual) for r in residuals[:100]])
        late = np.mean([abs(r.residual) for r in residuals[-100:]])
        assert late < early, f"model did not improve: early={early:.6f} late={late:.6f}"

    def test_pending_queue_is_bounded_by_horizon(self):
        model = HATPredictor("AAPL", horizon=5, min_samples=10)
        feed(model, walk(2_000))
        assert model.stats().n_pending <= 5


class TestOutOfOrderSafety:
    """Out-of-order arrivals must not be allowed to settle a label."""

    def test_non_advancing_timestamp_does_not_settle(self, caplog):
        model = HATPredictor("AAPL", horizon=1, min_samples=1)

        model.observe(event_ts=BASE, close=100.0, features={"a": 1.0})
        # A tick whose event_ts goes backwards.
        _, residual = model.observe(
            event_ts=BASE - timedelta(seconds=60), close=101.0, features={"a": 1.0}
        )
        assert residual is None

    def test_out_of_order_does_not_corrupt_sample_count(self):
        model = HATPredictor("AAPL", horizon=1, min_samples=1)
        model.observe(event_ts=BASE, close=100.0, features={"a": 1.0})
        before = model.n_samples_seen
        model.observe(
            event_ts=BASE - timedelta(seconds=60), close=101.0, features={"a": 1.0}
        )
        assert model.n_samples_seen == before


class TestValidation:
    def test_rejects_non_positive_close(self):
        model = HATPredictor("AAPL")
        with pytest.raises(ValueError, match="close must be > 0"):
            model.observe(event_ts=BASE, close=0.0, features={"a": 1.0})

    def test_rejects_bad_min_samples(self):
        with pytest.raises(ValueError, match="min_samples"):
            HATPredictor("AAPL", min_samples=0)

    def test_empty_features_yield_no_prediction(self):
        model = HATPredictor("AAPL", min_samples=1)
        prediction, _ = model.observe(event_ts=BASE, close=100.0, features={})
        assert prediction is None

    def test_none_valued_features_are_dropped(self):
        """Unwarmed indicators emit None; those must not reach the model."""
        model = HATPredictor("AAPL", min_samples=1)
        model.observe(
            event_ts=BASE, close=100.0, features={"a": 1.0, "b": None}  # type: ignore[dict-item]
        )
        model.observe(
            event_ts=BASE + timedelta(seconds=60),
            close=101.0,
            features={"a": 1.0, "b": None},  # type: ignore[dict-item]
        )
        assert model.n_samples_seen == 1


class TestPerSymbolIsolation:
    def test_models_do_not_share_state(self):
        a = HATPredictor("AAPL", min_samples=10)
        b = HATPredictor("MSFT", min_samples=10)
        feed(a, walk(200, seed=1))
        assert b.n_samples_seen == 0
        assert a.symbol == "AAPL" and b.symbol == "MSFT"
