"""A durable, partitioned, replayable event log on the local filesystem.

The default ``EventBus`` adapter. It exists so the whole pipeline runs with no
Docker, no JVM and no broker process — but it is a real broker, not a stand-in:
records are framed and CRC-checked on disk, partitions are assigned by a stable
hash, offsets are monotonic, consumer groups commit to sidecar files, and
replay from an arbitrary offset is supported.

Layout::

    <root>/<topic>/partition-000.log      framed records
    <root>/<topic>/partition-001.log
    <root>/<topic>/meta.json              partition count
    <root>/<topic>/__offsets__/<group>.json

Record frame::

    | offset u64 | key_len u32 | val_len u32 | ts_ms u64 | crc32 u32 | key | value |
      8            4             4             8           4

The CRC covers key+value and is what makes partial-write recovery possible: a
process killed mid-append leaves a short or corrupt trailing frame, which is
detected on open and truncated away rather than being served as a valid record.
Without it a crash during a demo would silently poison every downstream read.

Durability: ``fsync`` on commit boundaries (``flush()``), not on every append —
per-record fsync costs roughly two orders of magnitude in throughput and buys
little here, since a lost tail is recovered by replay from the last committed
offset anyway.

Concurrency: a per-partition ``threading.Lock`` guards appends within a
process. This is a single-process broker by design; cross-process writers are
not supported and would need file locking.
"""

from __future__ import annotations

import json
import logging
import os
import struct
import threading
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from packages.schemas.provenance import utcnow
from services.ports.event_bus import (
    BusAdapter,
    BusHealth,
    PublishResult,
    Record,
)

_LOG = logging.getLogger(__name__)

# > = big-endian, so log files are portable across architectures.
_HEADER = struct.Struct(">QIIQI")
_HEADER_SIZE = _HEADER.size  # 28
DEFAULT_ROOT = Path("data/bus")
DEFAULT_PARTITIONS = 4


class BusError(RuntimeError):
    """Unrecoverable bus problem. Never swallowed into a silent fallback."""


def partition_for(key: str, partitions: int) -> int:
    """Stable partition assignment.

    ``zlib.crc32`` rather than ``hash()``: Python randomises string hashing per
    process (PYTHONHASHSEED), so ``hash()`` would place the same symbol in
    different partitions on different runs and silently destroy per-symbol
    ordering across a restart.
    """
    if partitions < 1:
        raise ValueError(f"partitions must be >= 1, got {partitions}")
    return zlib.crc32(key.encode("utf-8")) % partitions


@dataclass(slots=True)
class _Partition:
    """One append-only segment file."""

    path: Path
    index: int
    next_offset: int
    lock: threading.Lock


class LocalLogBus:
    """Filesystem-backed implementation of the :class:`EventBus` port."""

    def __init__(
        self,
        root: Path | str = DEFAULT_ROOT,
        *,
        default_partitions: int = DEFAULT_PARTITIONS,
        fsync_on_flush: bool = True,
    ) -> None:
        self._root = Path(root)
        self._root.mkdir(parents=True, exist_ok=True)
        self._default_partitions = default_partitions
        self._fsync = fsync_on_flush
        self._topics: dict[str, list[_Partition]] = {}
        self._meta_lock = threading.Lock()
        self._closed = False

        for topic_dir in sorted(p for p in self._root.iterdir() if p.is_dir()):
            try:
                self._load_topic(topic_dir.name)
            except BusError as exc:  # pragma: no cover - defensive
                _LOG.warning("skipping unreadable topic %s: %s", topic_dir.name, exc)

    # ------------------------------------------------------------------ #
    # Topic management
    # ------------------------------------------------------------------ #

    @property
    def adapter(self) -> BusAdapter:
        return BusAdapter.LOCAL

    @property
    def root(self) -> Path:
        return self._root

    def _topic_dir(self, topic: str) -> Path:
        return self._root / topic

    def create_topic(self, topic: str, *, partitions: int | None = None) -> None:
        """Idempotent. Re-creating with a different partition count is refused.

        Changing partition count silently would remap every key and break
        ordering for every symbol already in the log, so it raises instead.
        """
        self._check_open()
        n = partitions if partitions is not None else self._default_partitions
        if n < 1:
            raise ValueError(f"partitions must be >= 1, got {n}")

        with self._meta_lock:
            tdir = self._topic_dir(topic)
            meta_path = tdir / "meta.json"

            if meta_path.exists():
                existing = json.loads(meta_path.read_text(encoding="utf-8"))["partitions"]
                if partitions is not None and existing != n:
                    raise BusError(
                        f"topic {topic!r} already exists with {existing} partitions; "
                        f"refusing to change to {n}. Repartitioning would remap every "
                        f"key and break per-symbol ordering for existing data."
                    )
                if topic not in self._topics:
                    self._load_topic(topic)
                return

            tdir.mkdir(parents=True, exist_ok=True)
            (tdir / "__offsets__").mkdir(exist_ok=True)
            meta_path.write_text(json.dumps({"partitions": n}), encoding="utf-8")
            for i in range(n):
                (tdir / f"partition-{i:03d}.log").touch()
            self._load_topic(topic)

    def _load_topic(self, topic: str) -> None:
        tdir = self._topic_dir(topic)
        meta_path = tdir / "meta.json"
        if not meta_path.exists():
            raise BusError(f"topic {topic!r} has no meta.json at {meta_path}")

        n = json.loads(meta_path.read_text(encoding="utf-8"))["partitions"]
        parts: list[_Partition] = []
        for i in range(n):
            path = tdir / f"partition-{i:03d}.log"
            path.touch(exist_ok=True)
            next_offset = self._recover_partition(path)
            parts.append(_Partition(path, i, next_offset, threading.Lock()))
        self._topics[topic] = parts

    @staticmethod
    def _recover_partition(path: Path) -> int:
        """Scan a segment, truncating any corrupt or partial trailing frame.

        Returns the next offset to write. This is what makes a mid-write crash
        recoverable instead of permanently poisoning the log.
        """
        valid_end = 0
        next_offset = 0

        with path.open("rb") as fh:
            while True:
                header = fh.read(_HEADER_SIZE)
                if len(header) < _HEADER_SIZE:
                    break  # partial header: stop here
                offset, key_len, val_len, _ts, crc = _HEADER.unpack(header)
                body = fh.read(key_len + val_len)
                if len(body) < key_len + val_len:
                    break  # partial body: stop here
                if zlib.crc32(body) != crc:
                    _LOG.warning(
                        "corrupt frame at offset %d in %s; truncating log here",
                        offset,
                        path.name,
                    )
                    break
                valid_end = fh.tell()
                next_offset = offset + 1

        actual = path.stat().st_size
        if valid_end < actual:
            _LOG.warning(
                "truncating %s from %d to %d bytes (partial trailing write)",
                path.name,
                actual,
                valid_end,
            )
            with path.open("r+b") as fh:
                fh.truncate(valid_end)

        return next_offset

    def topics(self) -> dict[str, int]:
        return {t: len(p) for t, p in self._topics.items()}

    def end_offsets(self, topic: str) -> dict[int, int]:
        return {p.index: p.next_offset for p in self._require_topic(topic)}

    def _require_topic(self, topic: str) -> list[_Partition]:
        parts = self._topics.get(topic)
        if parts is None:
            raise BusError(
                f"unknown topic {topic!r}. Known: {sorted(self._topics)}. "
                f"Call create_topic() first, or check configs/topics.yaml."
            )
        return parts

    # ------------------------------------------------------------------ #
    # Publishing
    # ------------------------------------------------------------------ #

    def publish(self, topic: str, *, key: str, value: bytes) -> PublishResult:
        self._check_open()
        parts = self._require_topic(topic)
        part = parts[partition_for(key, len(parts))]

        key_bytes = key.encode("utf-8")
        ts_ms = int(utcnow().timestamp() * 1000)
        body = key_bytes + value
        crc = zlib.crc32(body)

        with part.lock:
            offset = part.next_offset
            frame = _HEADER.pack(offset, len(key_bytes), len(value), ts_ms, crc) + body
            with part.path.open("ab") as fh:
                fh.write(frame)
                if self._fsync:
                    fh.flush()
                    os.fsync(fh.fileno())
            part.next_offset = offset + 1

        return PublishResult(topic=topic, partition=part.index, offset=offset)

    def publish_many(self, topic: str, records: list[tuple[str, bytes]]) -> int:
        """Append a batch, fsyncing once per partition rather than per record."""
        self._check_open()
        parts = self._require_topic(topic)
        grouped: dict[int, list[tuple[str, bytes]]] = {}
        for key, value in records:
            grouped.setdefault(partition_for(key, len(parts)), []).append((key, value))

        written = 0
        for idx, batch in grouped.items():
            part = parts[idx]
            with part.lock:
                with part.path.open("ab") as fh:
                    for key, value in batch:
                        key_bytes = key.encode("utf-8")
                        body = key_bytes + value
                        fh.write(
                            _HEADER.pack(
                                part.next_offset,
                                len(key_bytes),
                                len(value),
                                int(utcnow().timestamp() * 1000),
                                zlib.crc32(body),
                            )
                            + body
                        )
                        part.next_offset += 1
                        written += 1
                    if self._fsync:
                        fh.flush()
                        os.fsync(fh.fileno())
        return written

    # ------------------------------------------------------------------ #
    # Reading
    # ------------------------------------------------------------------ #

    def read_from(self, topic: str, partition: int, offset: int, limit: int) -> list[Record]:
        """Read up to ``limit`` records from ``offset`` in one partition."""
        parts = self._require_topic(topic)
        if not 0 <= partition < len(parts):
            raise BusError(
                f"partition {partition} out of range for topic {topic!r} "
                f"({len(parts)} partitions)"
            )
        part = parts[partition]
        out: list[Record] = []

        with part.path.open("rb") as fh:
            for record in self._iter_records(fh, topic, partition):
                if record.offset < offset:
                    continue
                out.append(record)
                if len(out) >= limit:
                    break
        return out

    @staticmethod
    def _iter_records(fh, topic: str, partition: int) -> Iterator[Record]:
        while True:
            header = fh.read(_HEADER_SIZE)
            if len(header) < _HEADER_SIZE:
                return
            offset, key_len, val_len, ts_ms, crc = _HEADER.unpack(header)
            body = fh.read(key_len + val_len)
            if len(body) < key_len + val_len or zlib.crc32(body) != crc:
                return
            yield Record(
                topic=topic,
                partition=partition,
                offset=offset,
                key=body[:key_len].decode("utf-8"),
                value=body[key_len:],
                timestamp_ms=ts_ms,
            )

    def subscribe(
        self, topic: str, *, group: str, from_beginning: bool = False
    ) -> "LocalLogConsumer":
        self._check_open()
        self._require_topic(topic)
        return LocalLogConsumer(self, topic, group, from_beginning=from_beginning)

    # ------------------------------------------------------------------ #

    def offsets_path(self, topic: str, group: str) -> Path:
        return self._topic_dir(topic) / "__offsets__" / f"{group}.json"

    def health(self) -> BusHealth:
        return BusHealth(
            adapter=BusAdapter.LOCAL,
            connected=not self._closed,
            detail=f"local append-only log at {self._root}",
            topics=self.topics(),
        )

    def _check_open(self) -> None:
        if self._closed:
            raise BusError("bus is closed")

    def close(self) -> None:
        self._closed = True


class LocalLogConsumer:
    """Consumer-group member over a :class:`LocalLogBus` topic.

    Reads every partition round-robin. Offsets live in a sidecar JSON file and
    are written only by :meth:`commit`, which is what makes delivery
    at-least-once: a crash between ``poll`` and ``commit`` replays the batch.
    """

    def __init__(
        self,
        bus: LocalLogBus,
        topic: str,
        group: str,
        *,
        from_beginning: bool = False,
    ) -> None:
        self._bus = bus
        self._topic = topic
        self._group = group
        self._path = bus.offsets_path(topic, group)
        self._n_partitions = bus.topics()[topic]
        self._closed = False

        committed = self._load_committed()
        if from_beginning or not committed:
            self._position = {i: 0 for i in range(self._n_partitions)}
        else:
            self._position = {
                i: committed.get(str(i), committed.get(i, 0))
                for i in range(self._n_partitions)
            }
        self._uncommitted = dict(self._position)

    def _load_committed(self) -> dict:
        if not self._path.exists():
            return {}
        try:
            return json.loads(self._path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            _LOG.warning(
                "offsets file %s is corrupt; restarting group %r from the beginning",
                self._path,
                self._group,
            )
            return {}

    def poll(self, max_records: int = 500, timeout_s: float = 0.5) -> list[Record]:
        """Fetch across partitions, oldest-first within each.

        ``timeout_s`` is accepted for protocol compatibility with the Kafka
        adapter and ignored: local reads never block.
        """
        if self._closed:
            raise BusError("consumer is closed")

        out: list[Record] = []
        for partition in range(self._n_partitions):
            if len(out) >= max_records:
                break
            got = self._bus.read_from(
                self._topic,
                partition,
                self._uncommitted[partition],
                max_records - len(out),
            )
            if got:
                out.extend(got)
                self._uncommitted[partition] = got[-1].offset + 1
        return out

    def commit(self) -> None:
        """Persist the position reached by the last poll.

        Written atomically via a temp file and ``os.replace`` — a partial
        offsets file would send the group back to zero and reprocess the whole
        log on the next start.
        """
        self._position = dict(self._uncommitted)
        # Recreate the offsets directory if it was removed underneath us: an
        # operator clearing state by hand should reset the group, not crash the
        # consumer on its next commit.
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({str(k): v for k, v in self._position.items()}), encoding="utf-8"
        )
        os.replace(tmp, self._path)

    def seek(self, partition: int, offset: int) -> None:
        if not 0 <= partition < self._n_partitions:
            raise BusError(f"partition {partition} out of range")
        if offset < 0:
            raise ValueError(f"offset must be >= 0, got {offset}")
        self._uncommitted[partition] = offset

    def seek_to_beginning(self) -> None:
        for i in range(self._n_partitions):
            self._uncommitted[i] = 0

    def position(self) -> dict[int, int]:
        return dict(self._uncommitted)

    def committed(self) -> dict[int, int]:
        return dict(self._position)

    def lag(self) -> int:
        ends = self._bus.end_offsets(self._topic)
        return sum(max(ends[i] - self._position.get(i, 0), 0) for i in ends)

    def close(self) -> None:
        self._closed = True
