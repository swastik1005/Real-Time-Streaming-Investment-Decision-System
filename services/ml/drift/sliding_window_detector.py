"""Sliding-window drift detector over a symbol's residual stream.

Report claims C-14 (buffers recent residuals, 300-tick window), C-17 (fires on
threshold breach and escalates).

**Window layout.** Two adjacent windows over the residual buffer: the older
half is the *reference*, the newer half is the *detection* window. Both default
to 300, the figure the report states, so the detector needs 600 residuals
before it can say anything.

**On reference contamination.** Because the reference window slides forward
too, a regime change eventually fills *both* windows and the detector falls
silent. That is deliberate, and it is the correct behaviour here rather than a
limitation to work around: the upstream HAT adapts to the new regime, so once
adaptation completes there genuinely is no *ongoing* drift to report — the new
regime has become the baseline. A frozen reference window would instead alert
forever after a single permanent shift. What the sliding design cannot do is
detect slow monotonic drift that stays inside the window's own span, which is
recorded as a known limitation rather than papered over.

**Debounce.** A regime shift persists across hundreds of ticks, so a detector
that tests every tick reports the same shift hundreds of times. A per-symbol
cooldown collapses that into one alert per episode. Without it the alert queue
saturates, the queue's drop counter climbs, and a real second event is lost
behind the noise of the first.
"""

from __future__ import annotations

import logging
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta

from packages.schemas.alerts import DriftAlert, DriftWindow, Severity

from .kl import DEFAULT_ALPHA as KL_ALPHA
from .kl import DEFAULT_BINS, KLResult, kl_divergence, kl_threshold_for
from .ks import DEFAULT_ALPHA as KS_ALPHA
from .ks import DEFAULT_MIN_EFFECT_SIZE, KSResult, ks_test

_LOG = logging.getLogger(__name__)

DEFAULT_WINDOW_SIZE = 300  # the figure stated in report section 5.3
DEFAULT_COOLDOWN_TICKS = 300
# Target rate at which the KL arm alone fires on a stationary series. The
# threshold is derived from this rather than hard-coded -- see
# kl.kl_threshold_for for why a fixed value cannot be correct across window
# sizes and bin counts.
DEFAULT_KL_FALSE_POSITIVE_RATE = 0.01

# Severity is graded on how far past its threshold the KL divergence sits.
# Multipliers rather than absolute values, so retuning the threshold retunes
# the grades with it instead of silently making every alert critical.
ELEVATED_MULTIPLIER = 2.0
CRITICAL_MULTIPLIER = 4.0


@dataclass(frozen=True, slots=True)
class DetectorConfig:
    """Tuning for one detector. Every value is a documented knob, not a literal."""

    window_size: int = DEFAULT_WINDOW_SIZE
    kl_bins: int = DEFAULT_BINS
    kl_alpha: float = KL_ALPHA
    ks_alpha: float = KS_ALPHA
    ks_min_effect_size: float = DEFAULT_MIN_EFFECT_SIZE
    cooldown_ticks: int = DEFAULT_COOLDOWN_TICKS
    kl_false_positive_rate: float = DEFAULT_KL_FALSE_POSITIVE_RATE
    # Leave as None to derive from window_size, kl_bins, and the target
    # false-positive rate. Set explicitly only to override that calibration.
    kl_threshold: float | None = None

    def __post_init__(self) -> None:
        if self.window_size < 2:
            raise ValueError(f"window_size must be >= 2, got {self.window_size}")
        if self.cooldown_ticks < 0:
            raise ValueError(f"cooldown_ticks must be >= 0, got {self.cooldown_ticks}")
        if self.kl_threshold is not None and self.kl_threshold <= 0:
            raise ValueError(f"kl_threshold must be > 0, got {self.kl_threshold}")

        if self.kl_threshold is None:
            # frozen dataclass: assign through object.__setattr__
            object.__setattr__(
                self,
                "kl_threshold",
                kl_threshold_for(
                    self.window_size,
                    bins=self.kl_bins,
                    false_positive_rate=self.kl_false_positive_rate,
                ),
            )

    @property
    def effective_kl_threshold(self) -> float:
        """The threshold actually in use, calibrated or overridden."""
        assert self.kl_threshold is not None  # set in __post_init__
        return self.kl_threshold


@dataclass(frozen=True, slots=True)
class DetectionOutcome:
    """The full result of one test, whether or not it fired.

    Returned even when no alert is raised so a caller can chart the statistics
    continuously — the dashboard's residual ribbon widens as KL rises, which
    needs the value on every tick, not only on alerts.
    """

    tested: bool
    alert: DriftAlert | None
    kl: KLResult | None
    ks: KSResult | None
    suppressed_by_cooldown: bool = False

    @property
    def fired(self) -> bool:
        return self.alert is not None


class SlidingWindowDetector:
    """Detects distributional shift in one symbol's residuals.

    One instance per symbol. Not thread-safe: the pipeline owns a detector per
    symbol and drives it from a single consumer, while the *queue* downstream
    is the component that crosses threads.
    """

    __slots__ = ("_symbol", "_config", "_buffer", "_timestamps", "_ticks", "_last_alert_tick")

    def __init__(self, symbol: str, config: DetectorConfig | None = None) -> None:
        self._symbol = symbol
        self._config = config or DetectorConfig()
        capacity = self._config.window_size * 2
        # maxlen bounds state at exactly the two windows -- O(window) not
        # O(stream), which is what makes this usable on a live feed.
        self._buffer: deque[float] = deque(maxlen=capacity)
        self._timestamps: deque[datetime] = deque(maxlen=capacity)
        self._ticks = 0
        self._last_alert_tick: int | None = None

    # ------------------------------------------------------------------ #

    @property
    def symbol(self) -> str:
        return self._symbol

    @property
    def config(self) -> DetectorConfig:
        return self._config

    @property
    def is_ready(self) -> bool:
        """True once both windows are full."""
        return len(self._buffer) == self._buffer.maxlen

    @property
    def buffered(self) -> int:
        return len(self._buffer)

    @property
    def required(self) -> int:
        return self._buffer.maxlen or 0

    def progress_message(self) -> str:
        """Human-readable readiness, for the dashboard's empty state.

        The brief asks empty states to be instructions rather than blanks:
        "needs 600 residuals — currently 118 for AAPL".
        """
        return (
            f"{self._symbol}: {self.buffered}/{self.required} residuals buffered "
            f"({self._config.window_size} reference + {self._config.window_size} detection)"
        )

    # ------------------------------------------------------------------ #

    def update(
        self, residual: float, *, event_ts: datetime, model_version: str = "hat-v1"
    ) -> DetectionOutcome:
        """Add one residual and test for drift.

        Returns an outcome describing what happened, including the statistics
        when a test ran and the reason when it did not.
        """
        if event_ts.tzinfo is None:
            raise ValueError("event_ts must be timezone-aware")

        self._buffer.append(residual)
        self._timestamps.append(event_ts)
        self._ticks += 1

        if not self.is_ready:
            return DetectionOutcome(tested=False, alert=None, kl=None, ks=None)

        size = self._config.window_size
        window = list(self._buffer)
        reference, detection = window[:size], window[size:]

        kl = kl_divergence(
            reference,
            detection,
            bins=self._config.kl_bins,
            alpha=self._config.kl_alpha,
        )
        ks = ks_test(
            reference,
            detection,
            alpha=self._config.ks_alpha,
            min_effect_size=self._config.ks_min_effect_size,
        )

        kl_triggers = kl.divergence > self._config.effective_kl_threshold
        if not (kl_triggers or ks.triggers):
            return DetectionOutcome(tested=True, alert=None, kl=kl, ks=ks)

        if self._in_cooldown():
            return DetectionOutcome(
                tested=True, alert=None, kl=kl, ks=ks, suppressed_by_cooldown=True
            )

        self._last_alert_tick = self._ticks
        alert = self._build_alert(kl, ks, detection, event_ts, model_version)

        _LOG.info(
            "drift detected: symbol=%s severity=%s kl=%.4f ks=%.4f p=%.2e",
            self._symbol,
            alert.severity.value,
            kl.divergence,
            ks.statistic,
            ks.p_value,
        )
        return DetectionOutcome(tested=True, alert=alert, kl=kl, ks=ks)

    # ------------------------------------------------------------------ #

    def _in_cooldown(self) -> bool:
        if self._last_alert_tick is None:
            return False
        return (self._ticks - self._last_alert_tick) < self._config.cooldown_ticks

    def _grade(self, kl: KLResult, ks: KSResult) -> Severity:
        """Grade on how far past threshold the KL divergence sits.

        KL carries the grading because it is unbounded and scales with the
        magnitude of the shift. The KS statistic saturates at 1.0 and so
        compresses exactly where the most severe events live.
        """
        threshold = self._config.effective_kl_threshold
        if kl.divergence >= threshold * CRITICAL_MULTIPLIER:
            return Severity.CRITICAL
        if kl.divergence >= threshold * ELEVATED_MULTIPLIER:
            return Severity.ELEVATED
        return Severity.LOW

    def _build_alert(
        self,
        kl: KLResult,
        ks: KSResult,
        detection: list[float],
        event_ts: datetime,
        model_version: str,
    ) -> DriftAlert:
        size = self._config.window_size
        stamps = list(self._timestamps)
        return DriftAlert(
            symbol=self._symbol,
            detected_at=event_ts,
            severity=self._grade(kl, ks),
            kl=kl.divergence,
            ks_stat=ks.statistic,
            p_value=ks.p_value,
            window=DriftWindow(
                start=stamps[size], end=stamps[-1], size=size
            ),
            residual_snapshot=list(detection),
            model_version=model_version,
        )

    def reset_cooldown(self) -> None:
        """Clear the debounce. For tests and for operator-forced re-evaluation."""
        self._last_alert_tick = None
