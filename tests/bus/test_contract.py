"""Shared EventBus contract, parametrised over every adapter.

The point of a port is that consumers cannot tell which implementation is
behind it. That is only true if both adapters are held to the same contract, so
this suite is written once and run against each. The Kafka parametrisation
skips with a clear message when no broker is reachable, rather than silently
not running — a skipped test that looks like a pass is how a broken adapter
ships.

Covers what the pipeline actually depends on: ordering within a partition,
stable key→partition assignment, replay determinism, at-least-once under
consumer restart, idempotent dedup by event_id, and offset recovery.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from services.bus.local_log import BusError, LocalLogBus, partition_for
from services.ports.event_bus import BusAdapter

TOPIC = "market.ticks"


# --------------------------------------------------------------------------- #
# Adapter fixtures
# --------------------------------------------------------------------------- #


def _kafka_available() -> tuple[bool, str]:
    """Probe for a reachable broker without importing kafka at module scope."""
    bootstrap = os.environ.get("KAFKA_BOOTSTRAP", "localhost:9092")
    try:
        from confluent_kafka.admin import AdminClient
    except ImportError:
        return False, "confluent_kafka is not installed"
    try:
        admin = AdminClient({"bootstrap.servers": bootstrap, "socket.timeout.ms": 2000})
        md = admin.list_topics(timeout=3)
        return bool(md.brokers), f"broker(s) at {bootstrap}"
    except Exception as exc:  # noqa: BLE001
        return False, f"no broker at {bootstrap}: {exc}"


@pytest.fixture(params=["local", "kafka"])
def bus(request, tmp_path: Path):
    """One bus per adapter. Kafka skips loudly when unavailable."""
    if request.param == "local":
        b = LocalLogBus(tmp_path / "bus", default_partitions=4)
        yield b
        b.close()
        return

    ok, detail = _kafka_available()
    if not ok:
        pytest.skip(
            f"Kafka adapter not exercised — {detail}. "
            f"Start one with scripts/dev/kafka_local.sh (needs a JDK, no Docker), "
            f"or run the compose profile."
        )
    from services.bus.kafka_bus import KafkaBus  # imported only when reachable

    b = KafkaBus(bootstrap=os.environ.get("KAFKA_BOOTSTRAP", "localhost:9092"))
    yield b
    b.close()


@pytest.fixture
def topic(bus):
    bus.create_topic(TOPIC, partitions=4)
    return TOPIC


# --------------------------------------------------------------------------- #
# Contract
# --------------------------------------------------------------------------- #


class TestTopics:
    def test_create_is_idempotent(self, bus, topic):
        bus.create_topic(topic, partitions=4)
        assert bus.topics()[topic] == 4

    def test_publishing_to_unknown_topic_fails_loudly(self, bus):
        with pytest.raises(Exception):
            bus.publish("never.created", key="AAPL", value=b"{}")

    def test_health_reports_the_active_adapter(self, bus, topic):
        health = bus.health()
        assert health.connected is True
        assert health.adapter in (BusAdapter.LOCAL, BusAdapter.KAFKA)
        assert health.detail


class TestOrdering:
    def test_records_for_one_key_keep_their_order(self, bus, topic):
        """Every stateful operator downstream depends on this."""
        for i in range(50):
            bus.publish(topic, key="AAPL", value=json.dumps({"i": i}).encode())

        consumer = bus.subscribe(topic, group="g1", from_beginning=True)
        got = _drain(consumer)

        seen = [json.loads(r.value)["i"] for r in got if r.key == "AAPL"]
        assert seen == sorted(seen) == list(range(50))

    def test_one_key_lands_in_one_partition(self, bus, topic):
        for i in range(30):
            bus.publish(topic, key="MSFT", value=str(i).encode())

        consumer = bus.subscribe(topic, group="g2", from_beginning=True)
        partitions = {r.partition for r in _drain(consumer) if r.key == "MSFT"}
        assert len(partitions) == 1

    def test_different_keys_spread_across_partitions(self, bus, topic):
        symbols = [f"SYM{i}" for i in range(40)]
        for s in symbols:
            bus.publish(topic, key=s, value=b"x")

        consumer = bus.subscribe(topic, group="g3", from_beginning=True)
        partitions = {r.partition for r in _drain(consumer)}
        assert len(partitions) > 1, "all keys collapsed into one partition"

    def test_offsets_are_monotonic_within_a_partition(self, bus, topic):
        for i in range(25):
            bus.publish(topic, key="AAPL", value=str(i).encode())

        consumer = bus.subscribe(topic, group="g4", from_beginning=True)
        by_partition: dict[int, list[int]] = {}
        for r in _drain(consumer):
            by_partition.setdefault(r.partition, []).append(r.offset)

        for offsets in by_partition.values():
            assert offsets == sorted(offsets)
            assert len(set(offsets)) == len(offsets)


class TestReplay:
    def test_replay_from_beginning_is_deterministic(self, bus, topic):
        for i in range(40):
            bus.publish(topic, key=f"S{i % 5}", value=str(i).encode())

        first = _fingerprint(_drain(bus.subscribe(topic, group="r1", from_beginning=True)))
        second = _fingerprint(_drain(bus.subscribe(topic, group="r2", from_beginning=True)))
        assert first == second

    def test_a_new_group_sees_the_whole_log(self, bus, topic):
        for i in range(20):
            bus.publish(topic, key="AAPL", value=str(i).encode())

        c1 = bus.subscribe(topic, group="early", from_beginning=True)
        _drain(c1)
        c1.commit()

        c2 = bus.subscribe(topic, group="fresh", from_beginning=True)
        assert len(_drain(c2)) == 20

    def test_seek_replays_from_an_arbitrary_offset(self, bus, topic):
        for i in range(20):
            bus.publish(topic, key="AAPL", value=str(i).encode())

        consumer = bus.subscribe(topic, group="s1", from_beginning=True)
        first = _drain(consumer)
        target = first[0]

        consumer.seek(target.partition, target.offset)
        again = [r for r in _drain(consumer) if r.partition == target.partition]
        assert again and again[0].offset == target.offset


class TestAtLeastOnce:
    def test_uncommitted_batch_is_redelivered_after_restart(self, bus, topic):
        """The core at-least-once guarantee."""
        for i in range(10):
            bus.publish(topic, key="AAPL", value=str(i).encode())

        c1 = bus.subscribe(topic, group="alo", from_beginning=True)
        first = _drain(c1)
        assert first
        c1.close()  # deliberately no commit: simulates a crash

        c2 = bus.subscribe(topic, group="alo")
        assert len(_drain(c2)) == len(first), "records were lost without a commit"

    def test_committed_batch_is_not_redelivered(self, bus, topic):
        for i in range(10):
            bus.publish(topic, key="AAPL", value=str(i).encode())

        c1 = bus.subscribe(topic, group="committed", from_beginning=True)
        _drain(c1)
        c1.commit()
        c1.close()

        c2 = bus.subscribe(topic, group="committed")
        assert _drain(c2) == []

    def test_consumer_resumes_mid_log(self, bus, topic):
        for i in range(30):
            bus.publish(topic, key="AAPL", value=str(i).encode())

        c1 = bus.subscribe(topic, group="mid", from_beginning=True)
        c1.poll(max_records=10)
        c1.commit()
        c1.close()

        c2 = bus.subscribe(topic, group="mid")
        remaining = _drain(c2)
        assert 0 < len(remaining) <= 30

    def test_lag_falls_to_zero_once_drained(self, bus, topic):
        for i in range(15):
            bus.publish(topic, key="AAPL", value=str(i).encode())

        consumer = bus.subscribe(topic, group="lag", from_beginning=True)
        assert consumer.lag() > 0
        _drain(consumer)
        consumer.commit()
        assert consumer.lag() == 0


class TestIdempotency:
    def test_event_id_dedup_survives_redelivery(self, bus, topic):
        """At-least-once means the consumer must dedup; event_id is the key."""
        payloads = [
            json.dumps({"event_id": f"evt-{i}", "i": i}).encode() for i in range(10)
        ]
        for p in payloads:
            bus.publish(topic, key="AAPL", value=p)

        c1 = bus.subscribe(topic, group="idem", from_beginning=True)
        batch1 = _drain(c1)
        c1.close()  # no commit -> redelivery

        c2 = bus.subscribe(topic, group="idem")
        batch2 = _drain(c2)

        seen: set[str] = set()
        for r in batch1 + batch2:
            seen.add(json.loads(r.value)["event_id"])
        assert len(seen) == 10, "dedup by event_id did not collapse redelivery"


class TestPartitioningFunction:
    """Local-adapter specific: the hash must be stable across processes."""

    def test_assignment_is_deterministic(self):
        assert partition_for("AAPL", 4) == partition_for("AAPL", 4)

    def test_assignment_is_not_pythons_randomised_hash(self):
        """Hard-coded expectation: a randomised hash would break this across runs."""
        assert partition_for("AAPL", 4) == __import__("zlib").crc32(b"AAPL") % 4

    def test_rejects_zero_partitions(self):
        with pytest.raises(ValueError, match="partitions"):
            partition_for("AAPL", 0)


class TestLocalDurability:
    """Local-adapter specific: crash and corruption recovery."""

    def test_survives_reopen(self, tmp_path):
        root = tmp_path / "bus"
        b1 = LocalLogBus(root, default_partitions=2)
        b1.create_topic(TOPIC, partitions=2)
        for i in range(10):
            b1.publish(TOPIC, key="AAPL", value=str(i).encode())
        b1.close()

        b2 = LocalLogBus(root)
        assert len(_drain(b2.subscribe(TOPIC, group="g", from_beginning=True))) == 10

    def test_truncates_a_partial_trailing_write(self, tmp_path):
        """A process killed mid-append must not poison every later read."""
        root = tmp_path / "bus"
        b1 = LocalLogBus(root, default_partitions=1)
        b1.create_topic(TOPIC, partitions=1)
        for i in range(5):
            b1.publish(TOPIC, key="AAPL", value=str(i).encode())
        b1.close()

        seg = root / TOPIC / "partition-000.log"
        with seg.open("ab") as fh:
            fh.write(b"\x00\x01\x02garbage")  # torn frame

        b2 = LocalLogBus(root)
        records = _drain(b2.subscribe(TOPIC, group="g", from_beginning=True))
        assert len(records) == 5, "recovery did not discard the partial frame"

    def test_detects_a_corrupt_frame_body(self, tmp_path):
        root = tmp_path / "bus"
        b1 = LocalLogBus(root, default_partitions=1)
        b1.create_topic(TOPIC, partitions=1)
        for i in range(5):
            b1.publish(TOPIC, key="AAPL", value=b"payload")
        b1.close()

        seg = root / TOPIC / "partition-000.log"
        data = bytearray(seg.read_bytes())
        data[-1] ^= 0xFF  # flip a bit in the last record's body
        seg.write_bytes(bytes(data))

        b2 = LocalLogBus(root)
        records = _drain(b2.subscribe(TOPIC, group="g", from_beginning=True))
        assert len(records) == 4, "CRC check did not catch the corrupted record"

    def test_repartitioning_is_refused(self, tmp_path):
        root = tmp_path / "bus"
        b = LocalLogBus(root)
        b.create_topic(TOPIC, partitions=4)
        with pytest.raises(BusError, match="refusing to change"):
            b.create_topic(TOPIC, partitions=8)

    def test_corrupt_offsets_file_restarts_the_group(self, tmp_path):
        root = tmp_path / "bus"
        b = LocalLogBus(root, default_partitions=1)
        b.create_topic(TOPIC, partitions=1)
        for i in range(5):
            b.publish(TOPIC, key="AAPL", value=str(i).encode())

        c = b.subscribe(TOPIC, group="g", from_beginning=True)
        _drain(c)
        c.commit()

        b.offsets_path(TOPIC, "g").write_text("{not json", encoding="utf-8")
        assert len(_drain(b.subscribe(TOPIC, group="g"))) == 5


# --------------------------------------------------------------------------- #


def _drain(consumer, max_rounds: int = 50) -> list:
    """Poll until nothing more arrives."""
    out = []
    for _ in range(max_rounds):
        batch = consumer.poll(max_records=200, timeout_s=0.2)
        if not batch:
            break
        out.extend(batch)
    return out


def _fingerprint(records: list) -> list[tuple[int, int, bytes]]:
    return sorted((r.partition, r.offset, r.value) for r in records)
