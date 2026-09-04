"""Replay producer: paces historical bars onto the EventBus in real time.

Talks to the ``EventBus`` port, so the same command drives the local log or
Kafka with no code change — only ``EVENT_BUS`` differs.

Scheduling (gap preservation, speed scaling, out-of-order and late injection)
lives in ``services.ingest.pacer`` and is pure. This module is the I/O around
it: load CSVs, build the plan, sleep, publish.

Usage::

    python -m services.ingest.replay --symbols AAPL,MSFT --speed 10 \\
        --inject-out-of-order 0.05 --inject-late 0.02
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from packages.schemas.events import DataSource
from packages.schemas.provenance import utcnow
from services.bus.local_log import LocalLogBus
from services.ingest.csv_source import ReplayDataError, load_directory
from services.ingest.drift_injection import DriftSpec, inject_regime_shift
from services.ingest.pacer import build_schedule, schedule_stats
from services.ports.event_bus import EventBus

_LOG = logging.getLogger("replay")

DEFAULT_TOPIC = "market.ticks"
DEFAULT_DATA_DIR = Path("data/replay")
# Progress cadence. Frequent enough to show life during a demo, rare enough not
# to drown the log.
PROGRESS_EVERY = 200


@dataclass(slots=True)
class ReplayStats:
    published: int = 0
    late: int = 0
    out_of_order: int = 0
    started_at: float = 0.0

    @property
    def elapsed_s(self) -> float:
        return time.monotonic() - self.started_at

    @property
    def rate(self) -> float:
        return self.published / self.elapsed_s if self.elapsed_s > 0 else 0.0


class Replayer:
    """Drives a scheduled plan onto the bus, honouring wall-clock offsets."""

    def __init__(
        self,
        bus: EventBus,
        *,
        topic: str = DEFAULT_TOPIC,
        partitions: int = 4,
    ) -> None:
        self._bus = bus
        self._topic = topic
        bus.create_topic(topic, partitions=partitions)
        self._stop = False

    def request_stop(self) -> None:
        self._stop = True

    def run(self, plan: list, *, progress: bool = True) -> ReplayStats:
        """Publish the plan, sleeping to match each event's emit offset."""
        stats = ReplayStats(started_at=time.monotonic())
        origin = time.monotonic()

        for i, scheduled in enumerate(plan, start=1):
            if self._stop:
                _LOG.info("stop requested; halting after %d event(s)", stats.published)
                break

            # Sleep until this event is due. Recomputed against the origin each
            # time rather than accumulated, so publish latency does not drift
            # the schedule.
            due = origin + scheduled.emit_offset_s
            delay = due - time.monotonic()
            if delay > 0:
                time.sleep(delay)

            tick = scheduled.tick
            # ingest_ts is stamped at publish, not at load: it means "when our
            # system first saw this event", which is what makes the latency
            # figures on the dashboard real.
            record = tick.model_copy(update={"ingest_ts": utcnow()})

            self._bus.publish(
                self._topic,
                key=record.symbol,
                value=record.model_dump_json().encode("utf-8"),
            )

            stats.published += 1
            stats.late += scheduled.late
            stats.out_of_order += scheduled.out_of_order

            if progress and i % PROGRESS_EVERY == 0:
                _LOG.info(
                    "published %d/%d  %.1f ev/s  late=%d out-of-order=%d",
                    i,
                    len(plan),
                    stats.rate,
                    stats.late,
                    stats.out_of_order,
                )

        return stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Replay historical bars onto the bus.")
    parser.add_argument("--symbols", default="", help="Comma-separated; default all.")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--topic", default=DEFAULT_TOPIC)
    parser.add_argument("--speed", type=float, default=10.0, help="Replay speed factor.")
    parser.add_argument(
        "--max-gap",
        type=float,
        default=2.0,
        help=(
            "Clamp on any single inter-arrival gap, in seconds. Multi-day CSVs "
            "contain overnight gaps that would otherwise dominate the replay."
        ),
    )
    parser.add_argument("--inject-out-of-order", type=float, default=0.0)
    parser.add_argument("--inject-late", type=float, default=0.0)
    parser.add_argument(
        "--inject-drift",
        action="append",
        default=[],
        metavar="SYMBOL:FRACTION[:DRIFT[:VOLMULT]]",
        help=(
            "Inject a labelled regime shift, e.g. AAPL:0.6. Modifies market "
            "data; logs a WARNING and is off unless explicitly requested."
        ),
    )
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--bus-root", type=Path, default=Path("data/bus"))
    parser.add_argument("--partitions", type=int, default=4)
    parser.add_argument(
        "--dry-run", action="store_true", help="Build and summarise the plan, publish nothing."
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s | %(message)s"
    )

    symbols = [s.strip() for s in args.symbols.split(",") if s.strip()] or None

    try:
        report = load_directory(args.data_dir, symbols=symbols, source=DataSource.REPLAY)
    except ReplayDataError as exc:
        # Fail loudly with the remedy, rather than replaying an empty stream.
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    _LOG.info("%s", report.summary())
    if report.rejected:
        _LOG.warning("%d row(s) rejected; first: %s", report.rejected_count, report.rejected[0])
    if not report.ticks:
        print("ERROR: no usable bars loaded", file=sys.stderr)
        return 2

    ticks = report.ticks
    if args.inject_drift:
        try:
            specs = [DriftSpec.parse(spec) for spec in args.inject_drift]
            ticks, shift_points = inject_regime_shift(ticks, specs, seed=args.seed)
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        for symbol, pivot in shift_points.items():
            print(f"  injected regime shift: {symbol} at bar {pivot}")

    plan = build_schedule(
        ticks,
        speed_factor=args.speed,
        out_of_order_rate=args.inject_out_of_order,
        late_rate=args.inject_late,
        max_gap_s=args.max_gap,
        seed=args.seed,
    )
    stats = schedule_stats(
        plan,
        requested_out_of_order_rate=args.inject_out_of_order,
        requested_late_rate=args.inject_late,
    )
    print("\nreplay plan:")
    print(stats.render())

    if args.dry_run:
        print("\n(dry run — nothing published)")
        return 0

    bus = LocalLogBus(args.bus_root, default_partitions=args.partitions)
    replayer = Replayer(bus, topic=args.topic, partitions=args.partitions)

    def _handle_signal(signum, _frame):
        _LOG.info("signal %s received", signum)
        replayer.request_stop()

    signal.signal(signal.SIGINT, _handle_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_signal)

    print(
        f"\npublishing to topic={args.topic} adapter={bus.adapter.value} "
        f"root={args.bus_root}\n"
    )
    result = replayer.run(plan)

    print(
        f"\npublished {result.published:,} event(s) in {result.elapsed_s:,.1f}s "
        f"({result.rate:,.1f} ev/s)"
    )
    for topic, offsets in (("end offsets", bus.end_offsets(args.topic)),):
        print(f"  {topic}: {offsets}")

    bus.close()
    return 0 if result.published else 1


if __name__ == "__main__":
    raise SystemExit(main())
