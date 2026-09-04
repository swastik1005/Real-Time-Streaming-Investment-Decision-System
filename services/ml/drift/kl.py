"""Histogram-based KL divergence between two residual windows.

Report claim C-15: "KL Divergence detects magnitude of distributional shift."

Three implementation choices decide whether this number means anything, and all
three are made explicitly here rather than left to a library default.

**1. Shared binning.** KL between two histograms is only defined if both use
the *same* bins. Binning each window independently and comparing bin `i` to bin
`i` compares different regions of the real line and produces a number that
looks like a divergence but is not one. Edges are therefore computed once over
the pooled sample and applied to both windows.

**2. Laplace smoothing.** ``KL(P||Q)`` is infinite wherever ``P > 0`` and
``Q == 0``. With 300 samples spread over 30 bins, empty tail bins are the norm,
not the exception — so an unsmoothed estimator returns ``inf`` on ordinary
data and every threshold comparison degenerates. Adding a pseudocount ``alpha``
to every bin before normalising bounds the result. The cost is a small
downward bias on genuinely disjoint distributions, which is the right trade:
a finite, comparable number beats an infinity.

**3. Direction.** KL is asymmetric. This computes ``KL(detection || reference)``
— "how surprising is the new data under the old model" — which is the quantity
that should rise when the world changes out from under a fitted model. The
reverse direction answers a different question and would react differently to
the same shift.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Sequence

import numpy as np

DEFAULT_BINS = 30
DEFAULT_ALPHA = 0.5  # Jeffreys prior; a standard, defensible pseudocount


def kl_threshold_for(
    window_size: int,
    *,
    bins: int = DEFAULT_BINS,
    false_positive_rate: float = 0.01,
) -> float:
    """Derive a KL alert threshold from a target false-positive rate.

    A hard-coded KL threshold cannot be correct, because the divergence between
    two samples drawn from the *same* distribution is not zero — it is a random
    quantity whose size depends on both the window length and the bin count. A
    fixed 0.10 sits near the 99th percentile of the null at 300 samples and 10
    bins, but near the *median* at 100 samples and 30 bins, where it fires
    almost every tick.

    Measured null percentiles for two independent N(0,1) draws (600 trials each,
    `benchmarks/drift_eval.py --calibrate` regenerates this):

        window  bins    p50     p95     p99
           100    30  0.2025  0.3082  0.3724
           300    30  0.0788  0.1200  0.1370
           300    10  0.0262  0.0513  0.0677
           500    30  0.0492  0.0738  0.0869

    Under the null, the multinomial goodness-of-fit asymptotic gives
    ``n · KL ~ χ²(bins − 1)`` for two equal-sized samples, so the threshold for
    a target false-positive rate is the corresponding chi-squared quantile
    divided by the window size. That expression tracks the measured table above
    and stays correct when either parameter is retuned.

    Laplace smoothing shrinks the observed divergence slightly relative to the
    asymptotic, so this returns a mildly conservative threshold — erring toward
    fewer false alarms, which is the right direction for something that
    escalates to an LLM workflow.
    """
    if window_size < 2:
        raise ValueError(f"window_size must be >= 2, got {window_size}")
    if bins < 2:
        raise ValueError(f"bins must be >= 2, got {bins}")
    if not 0.0 < false_positive_rate < 1.0:
        raise ValueError(
            f"false_positive_rate must be in (0, 1), got {false_positive_rate}"
        )

    from scipy import stats

    return float(stats.chi2.ppf(1.0 - false_positive_rate, bins - 1) / window_size)


@dataclass(frozen=True, slots=True)
class KLResult:
    """A KL computation and the binning that produced it."""

    divergence: float
    n_bins: int
    alpha: float
    reference_n: int
    detection_n: int
    bin_range: tuple[float, float]

    @property
    def is_finite(self) -> bool:
        return math.isfinite(self.divergence)


def kl_divergence(
    reference: Sequence[float],
    detection: Sequence[float],
    *,
    bins: int = DEFAULT_BINS,
    alpha: float = DEFAULT_ALPHA,
) -> KLResult:
    """KL(detection || reference) over a shared histogram.

    Args:
        reference: Baseline residuals.
        detection: Recent residuals to test against the baseline.
        bins: Histogram bin count. More bins resolve finer shape changes but
            need more samples per bin; 30 over a 300-sample window averages 10
            per bin, which is a reasonable floor.
        alpha: Laplace pseudocount added to every bin of both histograms.

    Returns:
        A :class:`KLResult`. The divergence is always finite and non-negative.

    Raises:
        ValueError: on empty input or non-positive parameters. An empty window
            has no distribution, so returning 0.0 would falsely read as
            "no drift".
    """
    if bins < 2:
        raise ValueError(f"bins must be >= 2, got {bins}")
    if alpha <= 0.0:
        raise ValueError(
            f"alpha must be > 0, got {alpha}; alpha=0 reintroduces the infinities "
            f"smoothing exists to prevent"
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

    pooled = np.concatenate([ref, det])
    lo, hi = float(pooled.min()), float(pooled.max())

    if lo == hi:
        # Both windows are a single constant value. They are identical
        # distributions, so the divergence is genuinely zero -- not a
        # degenerate case to be flagged.
        return KLResult(0.0, bins, alpha, ref.size, det.size, (lo, hi))

    # Pad the range so the extreme observations are not stuck on a boundary.
    pad = (hi - lo) * 0.01
    edges = np.linspace(lo - pad, hi + pad, bins + 1)

    ref_counts, _ = np.histogram(ref, bins=edges)
    det_counts, _ = np.histogram(det, bins=edges)

    # Smooth, then normalise. Order matters: normalising first and smoothing
    # after would not produce a proper distribution.
    q = (ref_counts + alpha) / (ref_counts.sum() + alpha * bins)  # reference
    p = (det_counts + alpha) / (det_counts.sum() + alpha * bins)  # detection

    divergence = float(np.sum(p * np.log(p / q)))

    # KL is non-negative analytically; floating point can return a value a few
    # ulps below zero when the distributions are near-identical.
    return KLResult(
        divergence=max(divergence, 0.0),
        n_bins=bins,
        alpha=alpha,
        reference_n=int(ref.size),
        detection_n=int(det.size),
        bin_range=(lo, hi),
    )
