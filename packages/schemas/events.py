"""Event models published to Kafka by the ingestion producers.

These are the wire contract for the ``market.ticks`` and ``market.news``
topics. Anything the pipeline consumes is validated against them at the
boundary, so a malformed producer fails loudly at the edge rather than
corrupting state deep in the stream.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import Field, field_validator, model_validator

from .provenance import ProvenanceMixin, make_event_id, utcnow


class DataSource(StrEnum):
    """Where a tick came from. Mirrors the ``DATA_SOURCE`` env var.

    Recorded on every event so a downstream consumer — and the dashboard's
    source pill — can always tell replayed data from live data. A system that
    cannot distinguish the two is one config change away from presenting a
    backtest as a live signal.
    """

    REPLAY = "replay"
    LIVE = "live"


class MarketTick(ProvenanceMixin):
    """A single OHLCV bar or trade print for one symbol.

    Note that ``bid``/``ask`` are optional and default to ``None``. The
    previous implementation synthesised them with ``random.uniform`` when the
    upstream source had no order book (see docs/MOCKS.md, M-1); a missing
    field is honest, a fabricated one is not. Consumers must render an absent
    spread as unavailable rather than substituting a value.
    """

    source: DataSource
    open: float = Field(gt=0, description="Bar open price.")
    high: float = Field(gt=0, description="Bar high price.")
    low: float = Field(gt=0, description="Bar low price.")
    close: float = Field(gt=0, description="Bar close price; the tick price.")
    volume: float = Field(ge=0, description="Bar volume in shares.")

    bid: float | None = Field(
        default=None,
        gt=0,
        description="Best bid, only when the upstream source publishes an order book.",
    )
    ask: float | None = Field(
        default=None,
        gt=0,
        description="Best ask, only when the upstream source publishes an order book.",
    )

    @model_validator(mode="after")
    def _check_bar_consistency(self) -> "MarketTick":
        """Reject bars that violate OHLC invariants."""
        if self.high < self.low:
            raise ValueError(f"high ({self.high}) < low ({self.low})")
        if not (self.low <= self.open <= self.high):
            raise ValueError(f"open ({self.open}) outside [low, high]")
        if not (self.low <= self.close <= self.high):
            raise ValueError(f"close ({self.close}) outside [low, high]")
        if self.bid is not None and self.ask is not None and self.bid > self.ask:
            raise ValueError(f"bid ({self.bid}) > ask ({self.ask})")
        return self

    # Plain properties, deliberately NOT pydantic computed fields. A computed
    # field is included by model_dump_json() but rejected on parse under
    # extra="forbid", so the model could not survive its own JSON round trip --
    # every event published to the bus failed validation on the way back in.
    # Derived values belong to the reader, not the wire.
    @property
    def spread(self) -> float | None:
        """Bid-ask spread, or ``None`` when the source has no order book."""
        if self.bid is None or self.ask is None:
            return None
        return self.ask - self.bid

    @property
    def mid_price(self) -> float | None:
        """Mid price, or ``None`` when the source has no order book."""
        if self.bid is None or self.ask is None:
            return None
        return (self.bid + self.ask) / 2.0

    @classmethod
    def from_bar(
        cls,
        *,
        source: DataSource,
        symbol: str,
        event_ts: datetime,
        open: float,
        high: float,
        low: float,
        close: float,
        volume: float,
        ingest_ts: datetime | None = None,
        bid: float | None = None,
        ask: float | None = None,
    ) -> "MarketTick":
        """Build a tick, deriving the deterministic ``event_id``."""
        return cls(
            event_id=make_event_id(source.value, symbol, event_ts),
            symbol=symbol,
            event_ts=event_ts,
            ingest_ts=ingest_ts or utcnow(),
            source=source,
            open=open,
            high=high,
            low=low,
            close=close,
            volume=volume,
            bid=bid,
            ask=ask,
        )


class NewsItem(ProvenanceMixin):
    """A news article associated with a symbol.

    ``sentiment`` is deliberately optional: it is populated only once a real
    scorer has run. A default of 0.0 would be indistinguishable from a genuine
    neutral reading, so absence is modelled explicitly.
    """

    source: DataSource
    headline: str = Field(min_length=1)
    url: str = Field(min_length=1, description="Canonical article URL; the dedup key.")
    body: str | None = None
    publisher: str | None = None
    sentiment: float | None = Field(
        default=None,
        ge=-1.0,
        le=1.0,
        description="Scored sentiment in [-1, 1]; None until a scorer has run.",
    )
    synthetic: bool = Field(
        default=False,
        description=(
            "True when the article is GenAI-authored rather than a real "
            "published item. Report Appendix B concedes the shipped news "
            "corpus is curated this way; any downstream justification built "
            "on it must surface that provenance rather than imply live news."
        ),
    )

    @field_validator("headline")
    @classmethod
    def _strip_headline(cls, v: str) -> str:
        return v.strip()
