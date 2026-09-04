"""Two-sample Kolmogorov–Smirnov test on residual windows.

Report claim C-16: "KS test detects shape/quantile change."

KL and KS answer different questions and are kept as separate signals rather
than blended into one score: KL measures the *magnitude* of divergence between
binned densities, KS measures the largest gap between the two empirical CDFs,
which is sensitive to shifts in shape and quantiles that a coarse histogram can
miss.

**Why a p-value alone is not a trigger.** With 300 samples per window the test
has enough power to reject at p < 0.05 on differences far too small to matter —
residual distributions are never *exactly* stationary, so with enough samples
the null is essentially always false. Firing on p alone would produce a
continuous stream of statistically-significant, practically-meaningless alerts.

**Why the default alpha is 1e-4 and not 0.01.** A conventional alpha is a
per-test error rate, which is the right quantity when a test is run once. This
detector tests on *every tick*, over heavily overlapping windows, so the
per-test rate compounds into the rate an operator actually experiences. See
``DEFAULT_ALPHA`` below for the measured sweep that fixed the value.

Escalation therefore requires **both**:

* ``p_value < alpha`` — the difference is unlikely to be sampling noise, and
* ``statistic > min_effect_size`` — the difference is large enough to care about.

The effect-size floor is the part that makes the detector usable, and it is the
part a naive implementation omits.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

import numpy as np
from scipy import stats

# NOT 0.05 or 0.01. Those are per-*test* rates, appropriate when a test is run
# once. This detector runs a test on every tick, so a nominal 1% per-test rate
# compounds across hundreds of overlapping windows: measured on a stationary
# series (window=150, 900 ticks, cooldown=300), alpha=1e-2 produced a false
# alert in 42.5% of trials. Measured sweep:
#
#     alpha    trial FPR    false alerts / 900 ticks
#     1e-2         42.5%                        0.42
#     1e-3         12.5%                        0.12
#     1e-4          2.5%                        0.03
#     1e-5          2.5%                        0.03
#
# 1e-4 is where the KS arm stops dominating; the residual 2.5% is the KL arm,
# so tightening further buys nothing. Regenerate with
# `python -m benchmarks.drift_eval`.
DEFAULT_ALPHA = 1e-4
# The KS statistic is the maximum vertical gap between two empirical CDFs, so
# it lives on [0, 1] and is directly interpretable: 0.15 means the CDFs differ
# by at least 15 percentage points somewhere. Chosen as a practical-significance
# floor, and configurable; benchmarks/drift_eval.py reports the sensitivity of
# the detector to this choice.
DEFAULT_MIN_EFFECT_SIZE = 0.15


@dataclass(frozen=True, slots=True)
class KSResult:
    """A two-sample KS test outcome and the thresholds it was judged against."""

    statistic: float
    p_value: float
    reference_n: int
    detection_n: int
    alpha: float
    min_effect_size: float

    @property
    def is_significant(self) -> bool:
        """Unlikely to be sampling noise."""
        return self.p_value < self.alpha

    @property
    def is_material(self) -> bool:
        """Large enough to act on."""
        return self.statistic > self.min_effect_size

    @property
    def triggers(self) -> bool:
        """Both conditions. Either alone is insufficient — see module docstring."""
        return self.is_significant and self.is_material


def ks_test(
    reference: Sequence[float],
    detection: Sequence[float],
    *,
    alpha: float = DEFAULT_ALPHA,
    min_effect_size: float = DEFAULT_MIN_EFFECT_SIZE,
) -> KSResult:
    """Run a two-sample KS test of ``detection`` against ``reference``.

    Raises:
        ValueError: on empty windows, non-finite values, or thresholds outside
            their valid ranges.
    """
    if not 0.0 < alpha < 1.0:
        raise ValueError(f"alpha must be in (0, 1), got {alpha}")
    if not 0.0 <= min_effect_size < 1.0:
        raise ValueError(
            f"min_effect_size must be in [0, 1), got {min_effect_size}; the KS "
            f"statistic is bounded by 1, so a floor of 1 could never trigger"
        )

    ref = np.asarray(reference, dtype=float)
    det = np.asarray(detection, dtype=float)
    if ref.size == 0 or det.size == 0:
        raise ValueError(
            f"both windows must be non-empty, got reference={ref.size}, "
            f"detection={det.size}"
        )
    if not np.all(np.isfinite(ref)) or not np.all(np.isfinite(det)):
        raise ValueError("windows must contain only finite values")

    result = stats.ks_2samp(det, ref)

    return KSResult(
        statistic=float(result.statistic),
        p_value=float(result.pvalue),
        reference_n=int(ref.size),
        detection_n=int(det.size),
        alpha=alpha,
        min_effect_size=min_effect_size,
    )
