"""The EventBus port: the seam between the pipeline and its transport.

Every producer and consumer depends on these protocols, never on Kafka or on
the local log directly. Adapter selection happens once, at startup, from
config — never with an inline ``try: import kafka except ImportError``, which
is how a missing runtime turns into eight blocked phases.

Both adapters are real implementations, not mocks. The local log genuinely
persists to disk, genuinely partitions by key, genuinely tracks consumer-group
offsets and genuinely replays. It is a different broker, not a pretend one, and
``tests/bus/test_contract.py`` holds both to the same contract.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol, runtime_checkable


class BusAdapter(StrEnum):
    """Which transport is active. Reported by /health so the dashboard can say."""

    LOCAL = "local"
    KAFKA = "kafka"


@dataclass(frozen=True, slots=True)
class Record:
    """One message read from the bus.

    ``offset`` is monotonic within ``(topic, partition)``. Ordering is
    guaranteed within a partition and explicitly *not* across partitions —
    the same guarantee Kafka gives, so code written against one adapter
    behaves the same on the other.
    """

    topic: str
    partition: int
    offset: int
    key: str
    value: bytes
    timestamp_ms: int


@dataclass(frozen=True, slots=True)
class PublishResult:
    topic: str
    partition: int
    offset: int


@dataclass(frozen=True, slots=True)
class BusHealth:
    """What /health reports about the transport."""

    adapter: BusAdapter
    connected: bool
    detail: str
    topics: dict[str, int]  # topic -> partition count
    consumer_lag: int | None = None


@runtime_checkable
class Consumer(Protocol):
    """A consumer-group member reading one or more partitions."""

    def poll(self, max_records: int = 500, timeout_s: float = 0.5) -> list[Record]:
        """Fetch up to ``max_records``. Returns [] when nothing is available."""
        ...

    def commit(self) -> None:
        """Persist the current position for this consumer group.

        Called *after* downstream work succeeds, which is what makes delivery
        at-least-once: a crash between poll and commit replays the batch.
        """
        ...

    def seek(self, partition: int, offset: int) -> None:
        """Reposition to an absolute offset, for replay."""
        ...

    def position(self) -> dict[int, int]:
        """Current next-offset per partition."""
        ...

    def lag(self) -> int:
        """Records between the committed position and the end of the log."""
        ...

    def close(self) -> None: ...


@runtime_checkable
class EventBus(Protocol):
    """A partitioned, durable, replayable append-only event transport."""

    @property
    def adapter(self) -> BusAdapter: ...

    def create_topic(self, topic: str, *, partitions: int = 1) -> None:
        """Idempotent. Creating an existing topic is not an error."""
        ...

    def publish(self, topic: str, *, key: str, value: bytes) -> PublishResult:
        """Append one record. Partition is chosen by hashing ``key``.

        Hashing must be stable across processes and runs — a randomised hash
        would scatter one symbol across partitions and destroy per-symbol
        ordering, which every stateful operator downstream depends on.
        """
        ...

    def subscribe(
        self, topic: str, *, group: str, from_beginning: bool = False
    ) -> Consumer:
        """Join a consumer group. Offsets resume from the group's last commit."""
        ...

    def topics(self) -> dict[str, int]:
        """Known topics and their partition counts."""
        ...

    def end_offsets(self, topic: str) -> dict[int, int]:
        """Next offset to be written, per partition."""
        ...

    def health(self) -> BusHealth: ...

    def close(self) -> None: ...
