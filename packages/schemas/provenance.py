"""Provenance envelope carried by every record moving through the pipeline.

Ground rule: every event carries ``event_id``, ``symbol``, ``event_ts``
(exchange/source time), ``ingest_ts`` (arrival at the producer), and
``process_ts`` (stamped by each stage). This is what makes the latency
claims in report section 6.1 measurable rather than asserted: stage latency is
``process_ts - ingest_ts`` on a real event, never a configured constant.

``event_id`` is *deterministic*. It is derived from (source, symbol, event_ts)
rather than randomly generated, so replaying the same source data twice
produces the same identifiers. That is what lets the Kafka consumer treat
``event_id`` as an idempotency key and makes at-least-once delivery safe to
replay (claim C-05). A random UUID here would silently break deduplication on
every restart.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from pydantic import BaseModel, ConfigDict, Field, field_validator

# Stable namespace for deterministic event ids. Changing this value changes
# every event id in the system and will break deduplication against data
# produced by an earlier version, so it is versioned deliberately.
EVENT_ID_NAMESPACE = uuid.UUID("6f2a1c4e-5b3d-4f7a-9c81-2e0d7a4b6c93")


def make_event_id(source: str, symbol: str, event_ts: datetime) -> str:
    """Derive a deterministic event id from the event's natural key.

    The same (source, symbol, event_ts) always yields the same id, across
    processes and across runs, so a replayed event is recognisably the *same*
    event rather than a new one.
    """
    key = f"{source}|{symbol}|{event_ts.astimezone(timezone.utc).isoformat()}"
    return str(uuid.uuid5(EVENT_ID_NAMESPACE, key))


def utcnow() -> datetime:
    """Timezone-aware UTC now.

    Used instead of ``datetime.utcnow()``, which returns a naive datetime and
    would make every latency subtraction in the pipeline wrong by the local
    UTC offset.
    """
    return datetime.now(timezone.utc)


class ProvenanceMixin(BaseModel):
    """Fields every pipeline record carries. Not instantiated directly."""

    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(
        description="Deterministic id derived from (source, symbol, event_ts)."
    )
    symbol: str = Field(description="Instrument symbol, e.g. AAPL.")
    event_ts: datetime = Field(
        description="Source/exchange time. When the event happened in the market."
    )
    ingest_ts: datetime = Field(
        description="Producer arrival time. When our system first saw the event."
    )
    process_ts: datetime | None = Field(
        default=None,
        description="Stamped by each processing stage as the record passes through.",
    )

    @field_validator("event_ts", "ingest_ts", "process_ts")
    @classmethod
    def _require_timezone(cls, v: datetime | None) -> datetime | None:
        """Reject naive datetimes at the boundary.

        A naive timestamp anywhere in the provenance chain makes every derived
        latency silently incorrect, so it is rejected on construction rather
        than tolerated and coerced.
        """
        if v is None:
            return None
        if v.tzinfo is None:
            raise ValueError(
                "timestamp must be timezone-aware; got a naive datetime. "
                "Use schemas.provenance.utcnow() or attach tzinfo explicitly."
            )
        return v.astimezone(timezone.utc)

    def stamp(self, at: datetime | None = None) -> "ProvenanceMixin":
        """Return a copy with ``process_ts`` set to now (or ``at``)."""
        return self.model_copy(update={"process_ts": at or utcnow()})

    @property
    def ingest_lag_ms(self) -> float:
        """Milliseconds between the event happening and us receiving it."""
        return (self.ingest_ts - self.event_ts).total_seconds() * 1000.0

    @property
    def process_lag_ms(self) -> float | None:
        """Milliseconds between receiving the event and this stage handling it.

        ``None`` until a stage has stamped ``process_ts``. Callers must render
        that as "not measured" rather than substituting zero.
        """
        if self.process_ts is None:
            return None
        return (self.process_ts - self.ingest_ts).total_seconds() * 1000.0
