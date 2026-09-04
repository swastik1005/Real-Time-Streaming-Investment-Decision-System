"""Pipeline health contract.

Mirrors the ``PipelineHealth`` TypeScript interface the dashboard consumes.

Design rule carried through every field: **a metric that has not been measured
is ``None``, never ``0``**. Zero is a legitimate reading for most of these
counters, so using it as a stand-in for "unknown" makes a broken collector
indistinguishable from a healthy idle system. The dashboard renders ``None`` as
an em dash; it must never render it as zero.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from .events import DataSource


class ComponentStatus(StrEnum):
    """Health of one subsystem."""

    UP = "up"
    DEGRADED = "degraded"
    DOWN = "down"


class LLMProvider(StrEnum):
    OPENAI = "openai"
    GEMINI = "gemini"


class PipelineHealth(BaseModel):
    """Snapshot of streaming health, served from ``GET /health/pipeline``."""

    model_config = ConfigDict(extra="forbid")

    data_source: DataSource
    speed_factor: float | None = Field(
        default=None,
        description="Replay acceleration factor; None when running live.",
    )

    kafka_connected: bool = Field(
        description=(
            "Whether the consumer currently holds a broker connection. When "
            "false the API returns 503 with a reason rather than serving "
            "stale state silently."
        )
    )

    ingest_rate: float | None = Field(
        default=None, description="Events/sec over the last window. None if not yet measured."
    )
    consumer_lag: int | None = Field(
        default=None, description="Total consumer-group lag in messages."
    )
    watermark_lag_ms: float | None = Field(
        default=None,
        description="Wall-clock now minus the current watermark, in milliseconds.",
    )
    late_events_total: int = Field(
        default=0,
        ge=0,
        description="Events that arrived behind the watermark but within allowed lateness.",
    )
    dropped_events_total: int = Field(
        default=0,
        ge=0,
        description=(
            "Events discarded for arriving beyond allowed lateness. Distinct "
            "from late_events_total: late events are still processed, dropped "
            "events are lost. Any non-zero value here is a data-loss signal."
        ),
    )

    # Populated from Phase 5 onward. None until those subsystems exist, so the
    # dashboard shows "not measured" rather than implying a quiet system.
    alert_queue_depth: int | None = None
    drift_events_per_hour: float | None = None
    llm_p95_ms: float | None = None
    llm_provider_active: LLMProvider | None = None
    universe_size: int | None = None

    components: dict[str, ComponentStatus] = Field(
        default_factory=dict,
        description="Per-subsystem status, e.g. {'kafka': 'up', 'pipeline': 'degraded'}.",
    )

    @property
    def is_degraded(self) -> bool:
        """True when any component is not fully up.

        A degraded system must look degraded — this drives the dashboard
        banner rather than being swallowed by a silent fallback.
        """
        return any(s is not ComponentStatus.UP for s in self.components.values())
