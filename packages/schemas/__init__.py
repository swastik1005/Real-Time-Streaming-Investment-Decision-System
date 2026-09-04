"""Shared typed boundaries for the streaming investment system.

Single source of truth for every cross-subsystem contract. Python services
import these models directly; the frontend consumes TypeScript types generated
from them, so neither side hand-writes the other's shape.

Ground rule: no dict-passing between subsystems. If a value crosses a service
boundary, it is modelled here first.
"""

from .alerts import (
    DriftAlert,
    DriftWindow,
    Justification,
    JustificationStatus,
    Severity,
    Source,
)
from .events import DataSource, MarketTick, NewsItem
from .health import ComponentStatus, LLMProvider, PipelineHealth
from .provenance import (
    EVENT_ID_NAMESPACE,
    ProvenanceMixin,
    make_event_id,
    utcnow,
)

__all__ = [
    "EVENT_ID_NAMESPACE",
    "ComponentStatus",
    "DataSource",
    "DriftAlert",
    "DriftWindow",
    "Justification",
    "JustificationStatus",
    "Severity",
    "Source",
    "LLMProvider",
    "MarketTick",
    "NewsItem",
    "PipelineHealth",
    "ProvenanceMixin",
    "make_event_id",
    "utcnow",
]
