"""Online Hoeffding Adaptive Tree with strict learn-after-predict discipline.

Report claims C-12 (HAT updates per tick via an online learning loop) and C-13
(residual = actual − prediction, computed in real time).

**The target.** The next-`h`-tick log return:

    y_t = log(close_{t+h} / close_t)

Not the price. A tree predicting price level on a trending series achieves a
high R² by learning the level and nothing about direction, which would make a
directional-accuracy claim meaningless.

**The learn-after-predict discipline — the part that matters most.** The label
for a prediction made at tick `t` is not knowable until tick `t+h`. So this
wrapper:

1. predicts on arrival at `t`, using only features available at `t`;
2. parks the (features, prediction) pair in a pending queue;
3. learns the pair only once tick `t+h` arrives and the true return is known.

Any code path that learns on the same tick it predicts is look-ahead leakage.
It would inflate directional accuracy — the figure report §6.2 states as
58–63% — into something unachievable live, silently. ``tests/ml/test_hat.py``
asserts that every learned sample's label timestamp is strictly *after* its
prediction timestamp, and fails if it is not.

**Warm-up.** Predictions are returned as ``None`` until the model has learned
``min_samples`` labelled examples. River returns ``0.0`` from an untrained
tree, and a stream of zeros is indistinguishable from a genuine "no move"
forecast — which would then produce residuals equal to the actual return and
look exactly like sustained drift.
"""

from __future__ import annotations

import logging
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Mapping

from river.tree import HoeffdingAdaptiveTreeRegressor

_LOG = logging.getLogger(__name__)

DEFAULT_HORIZON = 1
DEFAULT_MIN_SAMPLES = 100
MODEL_VERSION = "hat-v1"


@dataclass(frozen=True, slots=True)
class Prediction:
    """A forecast issued at ``event_ts``, before its label is knowable."""

    symbol: str
    event_ts: datetime
    predicted: float
    features: dict[str, float]
    model_version: str
    n_samples_seen: int


@dataclass(frozen=True, slots=True)
class Residual:
    """Realised error for one prediction, once its label arrived.

    Carries both timestamps so leakage is auditable after the fact rather than
    only at construction: ``label_ts`` must always be strictly later than
    ``predicted_at``.
    """

    symbol: str
    predicted_at: datetime
    label_ts: datetime
    predicted: float
    actual: float
    residual: float
    model_version: str
    n_samples_seen: int

    def __post_init__(self) -> None:
        if self.label_ts <= self.predicted_at:
            raise ValueError(
                f"look-ahead leakage: label_ts ({self.label_ts.isoformat()}) is not "
                f"after predicted_at ({self.predicted_at.isoformat()}). A residual "
                f"whose label was knowable at prediction time invalidates every "
                f"accuracy figure derived from it."
            )


@dataclass(slots=True)
class _Pending:
    """A prediction awaiting its label."""

    event_ts: datetime
    features: dict[str, float]
    predicted: float
    anchor_close: float
    n_samples_at_prediction: int


@dataclass(slots=True)
class ModelStats:
    """Gauges exported to Prometheus in Phase 10."""

    model_version: str
    n_samples_seen: int
    n_predictions: int
    n_pending: int
    tree_nodes: int | None
    tree_height: int | None
    is_warm: bool


class HATPredictor:
    """Per-symbol online regressor over incremental features.

    One instance per symbol. River models are stateful and not thread-safe, and
    a single shared model across symbols would learn a blend of unrelated
    return distributions.
    """

    __slots__ = (
        "_symbol",
        "_horizon",
        "_min_samples",
        "_model",
        "_pending",
        "_n_seen",
        "_n_predictions",
        "_history",
    )

    def __init__(
        self,
        symbol: str,
        *,
        horizon: int = DEFAULT_HORIZON,
        min_samples: int = DEFAULT_MIN_SAMPLES,
        seed: int = 42,
        **model_kwargs: Any,
    ) -> None:
        if horizon < 1:
            raise ValueError(
                f"horizon must be >= 1, got {horizon}; a horizon of 0 would make "
                f"the label knowable at prediction time"
            )
        if min_samples < 1:
            raise ValueError(f"min_samples must be >= 1, got {min_samples}")

        self._symbol = symbol
        self._horizon = horizon
        self._min_samples = min_samples
        self._model = HoeffdingAdaptiveTreeRegressor(seed=seed, **model_kwargs)
        # Bounded by `horizon`, so state stays O(horizon) not O(stream).
        self._pending: deque[_Pending] = deque(maxlen=horizon)
        self._n_seen = 0
        self._n_predictions = 0
        self._history: deque[float] = deque(maxlen=horizon + 1)

    # ------------------------------------------------------------------ #

    @property
    def symbol(self) -> str:
        return self._symbol

    @property
    def is_warm(self) -> bool:
        return self._n_seen >= self._min_samples

    @property
    def n_samples_seen(self) -> int:
        return self._n_seen

    def stats(self) -> ModelStats:
        return ModelStats(
            model_version=MODEL_VERSION,
            n_samples_seen=self._n_seen,
            n_predictions=self._n_predictions,
            n_pending=len(self._pending),
            tree_nodes=getattr(self._model, "n_nodes", None),
            tree_height=getattr(self._model, "height", None),
            is_warm=self.is_warm,
        )

    # ------------------------------------------------------------------ #

    def observe(
        self,
        *,
        event_ts: datetime,
        close: float,
        features: Mapping[str, float],
    ) -> tuple[Prediction | None, Residual | None]:
        """Consume one tick: settle any due label, then predict.

        Returns the prediction issued at this tick (``None`` until warm) and
        the residual that became knowable at this tick (``None`` when nothing
        was due).

        Order matters: the due label is settled *first*, so the model learns
        from it before predicting the current tick. That is legitimate — the
        settled label describes a tick `horizon` steps in the past — and it is
        what makes the loop genuinely online rather than batch-trained.
        """
        if close <= 0:
            raise ValueError(f"close must be > 0 for a log return, got {close}")

        residual = self._settle_due_label(event_ts=event_ts, close=close)
        prediction = self._predict(event_ts=event_ts, close=close, features=features)
        return prediction, residual

    # ------------------------------------------------------------------ #

    def _settle_due_label(self, *, event_ts: datetime, close: float) -> Residual | None:
        """Learn from the prediction whose horizon has now elapsed."""
        if len(self._pending) < self._horizon:
            return None

        due = self._pending[0]
        if due.event_ts >= event_ts:
            # Out-of-order arrival: the "future" tick is not actually later.
            # Learning here would use a label from the prediction's own instant
            # or earlier, which is leakage. Skip rather than corrupt the model.
            _LOG.warning(
                "%s: skipping label settlement, pending prediction at %s is not "
                "older than arriving tick at %s (out-of-order input)",
                self._symbol,
                due.event_ts.isoformat(),
                event_ts.isoformat(),
            )
            return None

        self._pending.popleft()

        import math

        actual = math.log(close / due.anchor_close)

        # Learn only now, when the label is genuinely knowable.
        self._model.learn_one(due.features, actual)
        self._n_seen += 1

        # No residual before warm-up: `due.predicted` would be a placeholder,
        # and a residual computed against it would be pure noise fed straight
        # into the drift detector.
        if due.n_samples_at_prediction < self._min_samples:
            return None

        return Residual(
            symbol=self._symbol,
            predicted_at=due.event_ts,
            label_ts=event_ts,
            predicted=due.predicted,
            actual=actual,
            residual=actual - due.predicted,
            model_version=MODEL_VERSION,
            n_samples_seen=self._n_seen,
        )

    def _predict(
        self,
        *,
        event_ts: datetime,
        close: float,
        features: Mapping[str, float],
    ) -> Prediction | None:
        """Issue a forecast for the next `horizon` ticks and park it."""
        feats = {k: float(v) for k, v in features.items() if v is not None}
        if not feats:
            # Nothing to predict from -- the indicators have not warmed up yet.
            return None

        raw = float(self._model.predict_one(feats))
        self._pending.append(
            _Pending(
                event_ts=event_ts,
                features=feats,
                predicted=raw,
                anchor_close=close,
                n_samples_at_prediction=self._n_seen,
            )
        )

        if not self.is_warm:
            return None

        self._n_predictions += 1
        return Prediction(
            symbol=self._symbol,
            event_ts=event_ts,
            predicted=raw,
            features=feats,
            model_version=MODEL_VERSION,
            n_samples_seen=self._n_seen,
        )
