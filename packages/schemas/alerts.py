"""Drift alert contract.

Mirrors the ``DriftAlert`` TypeScript interface the dashboard consumes, and is
the payload the Phase 5 detector pushes onto the global alert queue.

Every alert carries the evidence that produced it — both test statistics, the
window bounds, and a snapshot of the residuals — so a reader can audit *why* it
fired rather than taking the severity label on trust. An alert that says only
"drift, critical" is not actionable and not checkable.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .provenance import utcnow


class Severity(StrEnum):
    """How far past threshold the evidence sits.

    Ordered, so ``>=`` comparisons drive the dispatcher's escalation threshold.
    """

    LOW = "low"
    ELEVATED = "elevated"
    CRITICAL = "critical"

    @property
    def rank(self) -> int:
        return {"low": 0, "elevated": 1, "critical": 2}[self.value]

    def __ge__(self, other: object) -> bool:  # type: ignore[override]
        if isinstance(other, Severity):
            return self.rank >= other.rank
        return NotImplemented

    def __gt__(self, other: object) -> bool:  # type: ignore[override]
        if isinstance(other, Severity):
            return self.rank > other.rank
        return NotImplemented


class JustificationStatus(StrEnum):
    """Whether the interpretability layer explained this alert.

    ``UNEXPLAINED`` is a first-class outcome, not an error to be hidden. An
    alert the LLM could not ground in retrieved documents must be visibly
    unexplained rather than dressed in a plausible ungrounded narrative.
    """

    PENDING = "pending"
    EXPLAINED = "explained"
    UNEXPLAINED = "unexplained"


class Source(BaseModel):
    """A retrieved document cited by a justification."""

    model_config = ConfigDict(extra="forbid")

    doc_id: str = Field(min_length=1)
    title: str
    url: str | None = None


class Justification(BaseModel):
    """An LLM explanation, with the documents it was grounded in."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1)
    sources: list[Source] = Field(min_length=1)

    @field_validator("sources")
    @classmethod
    def _require_citations(cls, v: list[Source]) -> list[Source]:
        """A justification with no sources is a hallucination, not an answer.

        Enforced in the type so the retry-then-mark-unexplained path in the
        interpretability layer cannot be short-circuited by a caller that
        simply drops the citations.
        """
        if not v:
            raise ValueError(
                "justification must cite at least one retrieved document; "
                "an uncited explanation is ungrounded and must be rejected"
            )
        return v


class DriftWindow(BaseModel):
    """The residual window the tests were computed over."""

    model_config = ConfigDict(extra="forbid")

    start: datetime
    end: datetime
    size: int = Field(gt=0)

    @field_validator("start", "end")
    @classmethod
    def _require_tz(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("window bounds must be timezone-aware")
        return v


class DriftAlert(BaseModel):
    """One detected distributional shift in a symbol's residual stream."""

    model_config = ConfigDict(extra="forbid")

    alert_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    symbol: str = Field(min_length=1)
    detected_at: datetime = Field(default_factory=utcnow)
    severity: Severity

    # Evidence. Both statistics are carried even when only one crossed its
    # threshold, so a reader can see which test drove the alert.
    kl: float = Field(ge=0.0, description="KL divergence, detection vs reference.")
    ks_stat: float = Field(
        ge=0.0, le=1.0, description="Two-sample KS statistic (sup |CDF difference|)."
    )
    p_value: float = Field(ge=0.0, le=1.0, description="KS test p-value.")

    window: DriftWindow
    residual_snapshot: list[float] = Field(
        description="The detection-window residuals, so the alert is auditable."
    )

    model_version: str
    status: JustificationStatus = JustificationStatus.PENDING
    justification: Justification | None = None

    @field_validator("detected_at")
    @classmethod
    def _require_tz(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("detected_at must be timezone-aware")
        return v

    # Plain property, not a computed field: DriftAlert is serialised onto the
    # bus and over SSE, and a computed field would be emitted by
    # model_dump_json() then rejected on parse under extra="forbid".
    @property
    def triggering_tests(self) -> list[str]:
        """Which evidence is present. Populated by the detector's thresholds."""
        return [k for k, present in (("kl", self.kl > 0.0), ("ks", self.ks_stat > 0.0)) if present]

    def with_justification(self, justification: Justification) -> "DriftAlert":
        """Return a copy marked explained."""
        return self.model_copy(
            update={
                "justification": justification,
                "status": JustificationStatus.EXPLAINED,
            }
        )

    def mark_unexplained(self) -> "DriftAlert":
        """Return a copy marked unexplained after a failed grounding attempt."""
        return self.model_copy(
            update={"status": JustificationStatus.UNEXPLAINED, "justification": None}
        )
