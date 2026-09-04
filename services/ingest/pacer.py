"""Replay scheduling: turn a list of historical bars into an emission plan.

This module is deliberately pure — no Kafka, no sleeping, no clock reads. It
takes bars in and returns *when* each should be emitted relative to replay
start. All the behaviour worth testing (gap preservation, speed scaling,
out-of-order injection, late injection, determinism) lives here and can be
exercised without a broker, a container, or a wall-clock wait.

``services/ingest/replay.py`` supplies the I/O around it.

Two distinct fault injections, which the report's claim C-07 conflates:

* **out-of-order** — the event arrives *after* an event with a later
  ``event_ts``, but still inside the pipeline's allowed lateness. A correct
  windowing implementation must still produce the right answer. This tests
  correctness.
* **late** — the event arrives *beyond* allowed lateness. The pipeline is
  entitled to count it (``late_events_total``) or drop it
  (``dropped_events_total``), but it must never silently corrupt a window.
  This tests observability.

Both are driven by a seeded RNG so a given ``(seed, rates)`` always produces
the same plan. Without that, "deterministic output under out-of-order input"
is untestable.
"""

from __future__ import annotations

import logging
import random
from dataclasses import dataclass, replace
from typing import Iterable, Literal, Sequence

from packages.schemas import MarketTick

_LOG = logging.getLogger(__name__)

# What the generator intended for an event, as opposed to what a consumer
# observes about its arrival.
Injection = Literal["none", "out_of_order", "late"]

# Injection strength, in event *positions* overtaken. Speed-invariant by
# construction: displacing an event past N later events puts it exactly N
# events' worth of event time behind the watermark, whatever the replay speed.
OUT_OF_ORDER_MIN_SLOTS = 1
OUT_OF_ORDER_MAX_SLOTS = 3
LATE_MIN_SLOTS = 4
LATE_MAX_SLOTS = 10


def _delay_for_slots(
    base_offsets: list[float],
    event_seconds: list[float],
    max_event_lag_s: float,
    i: int,
    slots: int,
) -> float:
    """Delay needed to land ``slots`` positions later in arrival order.

    The target is additionally walked back so the resulting *event-time* lag
    stays under ``max_event_lag_s``. Real market data contains overnight and
    weekend gaps: an event just before a session close, displaced by ten
    arrival positions, lands after events from the next trading day and is
    suddenly ~17 hours behind the watermark. That is not a realistic late
    arrival, and no sane pipeline budget can absorb it -- it was the last
    remaining dropped event in an otherwise clean replay.
    """
    target = min(i + slots, len(base_offsets) - 1)
    while target > i and (event_seconds[target] - event_seconds[i]) > max_event_lag_s:
        target -= 1
    if target <= i:
        return 0.0
    # Land just past the target event so the ordering is unambiguous.
    return (base_offsets[target] - base_offsets[i]) + 1e-6


@dataclass(frozen=True, slots=True)
class ScheduledEvent:
    """One bar and the moment it should be published.

    ``emit_offset_s`` is seconds from the start of the replay. ``event_ts`` on
    the tick is never modified by injection — only *arrival* is perturbed,
    which is what out-of-order and lateness actually mean.

    Two related but distinct fields, deliberately kept apart:

    * ``injected`` — what the generator *intended*, drawn once per event, so
      the two fault kinds stay mutually exclusive and their rates mean what
      they say.
    * ``out_of_order`` — what a consumer will actually *observe*, derived from
      the finished arrival order. A late event is normally also out of order,
      so these two are not mutually exclusive and must not be conflated.
    """

    emit_offset_s: float
    tick: MarketTick
    out_of_order: bool = False
    late: bool = False
    injected: Injection = "none"


def _mark_out_of_order(plan: list[ScheduledEvent]) -> list[ScheduledEvent]:
    """Set ``out_of_order`` from actual arrival order.

    An event is out of order exactly when some event with a strictly later
    ``event_ts`` arrived before it — the definition a stream consumer would
    apply. Computed with a single forward scan tracking the maximum
    ``event_ts`` seen so far.
    """
    result: list[ScheduledEvent] = []
    max_event_ts = None
    for ev in plan:
        is_ooo = max_event_ts is not None and ev.tick.event_ts < max_event_ts
        result.append(replace(ev, out_of_order=is_ooo))
        if max_event_ts is None or ev.tick.event_ts > max_event_ts:
            max_event_ts = ev.tick.event_ts
    return result


def build_schedule(
    ticks: Sequence[MarketTick],
    *,
    speed_factor: float = 1.0,
    out_of_order_rate: float = 0.0,
    late_rate: float = 0.0,
    max_gap_s: float | None = None,
    seed: int = 0,
) -> list[ScheduledEvent]:
    """Build a deterministic emission plan.

    Args:
        ticks: Bars in source order. Need not be sorted; sorted internally by
            ``event_ts`` so the baseline plan is always in true event order.
        speed_factor: Replay acceleration. ``10`` replays ten minutes of
            market time in one minute. Inter-arrival *gaps* are preserved and
            divided by this factor, so burstiness in the source survives —
            a fixed-interval emitter would flatten exactly the microstructure
            the pipeline is meant to cope with.
        out_of_order_rate: Fraction of events to displace 1-3 positions later
            in arrival order.
        late_rate: Fraction of events to displace further back in arrival
            order (4-10 positions), so they land well behind the watermark.
        max_gap_s: Optional clamp on any single post-compression gap. Multi-day
            source data contains overnight and weekend gaps that dominate the
            replay — four days of 5-minute bars at 60x is 99 minutes of
            wall clock, almost all of it idle. Clamping collapses those dead
            stretches. Default ``None`` preserves gaps exactly; when set, the
            plan is no longer gap-faithful and the CLI says so in its summary.
        seed: RNG seed. Same seed, same plan.

    Returns:
        Events sorted by ``emit_offset_s``. Note this is *arrival* order, which
        for a non-zero injection rate deliberately differs from ``event_ts``
        order.

    Raises:
        ValueError: if rates are outside [0, 1], speed_factor is not positive,
            or the two injection rates together exceed 1.
    """
    if speed_factor <= 0:
        raise ValueError(f"speed_factor must be > 0, got {speed_factor}")
    for name, rate in (("out_of_order_rate", out_of_order_rate), ("late_rate", late_rate)):
        if not 0.0 <= rate <= 1.0:
            raise ValueError(f"{name} must be in [0, 1], got {rate}")
    if out_of_order_rate + late_rate > 1.0:
        raise ValueError(
            "out_of_order_rate + late_rate must be <= 1.0, got "
            f"{out_of_order_rate + late_rate}"
        )
    if max_gap_s is not None and max_gap_s <= 0:
        raise ValueError(f"max_gap_s must be > 0 when set, got {max_gap_s}")

    if not ticks:
        return []

    ordered = sorted(ticks, key=lambda t: (t.event_ts, t.symbol))
    rng = random.Random(seed)

    # Walk the timeline accumulating compressed gaps, so an optional clamp can
    # be applied per gap. With max_gap_s=None this is exactly
    # (event_ts - origin) / speed_factor.
    base_offsets: list[float] = [0.0]
    for prev, cur in zip(ordered, ordered[1:]):
        gap = (cur.event_ts - prev.event_ts).total_seconds() / speed_factor
        if max_gap_s is not None:
            gap = min(gap, max_gap_s)
        base_offsets.append(base_offsets[-1] + gap)

    # Event-time positions, and a lag ceiling derived from the *median* gap so
    # it reflects normal spacing rather than session boundaries.
    origin_ts = ordered[0].event_ts
    event_seconds = [(t.event_ts - origin_ts).total_seconds() for t in ordered]
    gaps = sorted(
        b - a for a, b in zip(event_seconds, event_seconds[1:]) if b > a
    )
    median_gap = gaps[len(gaps) // 2] if gaps else 1.0
    max_event_lag_s = median_gap * (LATE_MAX_SLOTS + 1)

    scheduled: list[ScheduledEvent] = []
    unreachable_out_of_order = 0
    for i, tick in enumerate(ordered):
        base_offset = base_offsets[i]

        # Draw once per event so the two injections are mutually exclusive and
        # their rates mean what they say. Drawing twice would let an event be
        # both, making the effective rates unstateable.
        draw = rng.random()
        late = False
        injected: Injection = "none"
        delay = 0.0

        if draw < late_rate:
            late = True
            injected = "late"
            # Displace by a bounded number of event *positions* rather than by
            # a fixed wall-clock delay. Position displacement is invariant to
            # speed_factor; a wall-clock delay is not. At 50,000x a 3-second
            # delay pushed events days behind the watermark in event time, so
            # every injected "late" event was unprocessable however generous
            # the pipeline's budget -- 15 of them were still dropped at a
            # 24-hour budget. Positions map directly onto the event-time lag
            # the pipeline actually measures.
            slots = rng.randint(LATE_MIN_SLOTS, LATE_MAX_SLOTS)
            delay = _delay_for_slots(
                base_offsets, event_seconds, max_event_lag_s, i, slots
            )
        elif draw < late_rate + out_of_order_rate:
            slots = rng.randint(OUT_OF_ORDER_MIN_SLOTS, OUT_OF_ORDER_MAX_SLOTS)
            delay = _delay_for_slots(
                base_offsets, event_seconds, max_event_lag_s, i, slots
            )
            if delay <= 0.0:
                # Nothing later to overtake (tail of the stream).
                delay = 0.0
                unreachable_out_of_order += 1
            else:
                injected = "out_of_order"

        scheduled.append(
            ScheduledEvent(
                emit_offset_s=base_offset + delay,
                tick=tick,
                late=late,
                injected=injected,
            )
        )

    # Sort by arrival. Ties break on event_ts then symbol so the plan is fully
    # deterministic rather than dependent on sort stability.
    scheduled.sort(key=lambda s: (s.emit_offset_s, s.tick.event_ts, s.tick.symbol))

    # Derive out_of_order from the *finished* plan rather than from the delay
    # that was applied. Injection is per-event and independent, so a successor
    # may itself be delayed and never actually be overtaken. Only the completed
    # arrival order knows which events truly landed out of order, and the flag
    # must describe the stream a consumer will see, not the intent behind it.
    scheduled = _mark_out_of_order(scheduled)

    if unreachable_out_of_order:
        _LOG.warning(
            "out-of-order injection under-delivered: %d event(s) sit at the tail "
            "of the stream with nothing later to overtake.",
            unreachable_out_of_order,
        )

    return scheduled


@dataclass(frozen=True, slots=True)
class ScheduleStats:
    """Requested vs. actually achieved injection, for honest reporting.

    The replay CLI prints this. A run that asked for 5% disorder and delivered
    0% must say so rather than letting a downstream test pass vacuously.
    """

    total: int
    injected_out_of_order: int
    observed_out_of_order: int
    late: int
    inversions: int
    duration_s: float
    requested_out_of_order_rate: float
    requested_late_rate: float

    @property
    def achieved_out_of_order_rate(self) -> float:
        """Rate of *intended* reordering actually applied.

        Measured on intent, not observation: observed disorder also counts
        events displaced by other events' delays, which would mask a
        generator that injected nothing.
        """
        return self.injected_out_of_order / self.total if self.total else 0.0

    @property
    def achieved_late_rate(self) -> float:
        return self.late / self.total if self.total else 0.0

    @property
    def out_of_order_shortfall(self) -> bool:
        """True when materially less disorder was delivered than requested."""
        return (
            self.requested_out_of_order_rate > 0.0
            and self.achieved_out_of_order_rate < self.requested_out_of_order_rate * 0.5
        )

    def render(self) -> str:
        lines = [
            f"  events scheduled : {self.total:,}",
            f"  replay duration  : {self.duration_s:,.1f}s",
            f"  out-of-order     : {self.injected_out_of_order:,} injected "
            f"({self.achieved_out_of_order_rate:.1%} achieved / "
            f"{self.requested_out_of_order_rate:.1%} requested)",
            f"  observed disorder: {self.observed_out_of_order:,} event(s) arrive "
            f"after a later-timestamped event",
            f"  late             : {self.late:,} "
            f"({self.achieved_late_rate:.1%} achieved / "
            f"{self.requested_late_rate:.1%} requested)",
            f"  arrival inversions: {self.inversions:,}",
        ]
        if self.out_of_order_shortfall:
            lines.append(
                "  WARNING: out-of-order injection under-delivered. Event spacing "
                "exceeds the lateness budget; raise --allowed-lateness or lower "
                "--speed to reorder events without making them late."
            )
        return "\n".join(lines)


def schedule_stats(
    events: Sequence[ScheduledEvent],
    *,
    requested_out_of_order_rate: float = 0.0,
    requested_late_rate: float = 0.0,
) -> ScheduleStats:
    """Summarise what a plan actually contains."""
    return ScheduleStats(
        total=len(events),
        injected_out_of_order=sum(e.injected == "out_of_order" for e in events),
        observed_out_of_order=sum(e.out_of_order for e in events),
        late=sum(e.late for e in events),
        inversions=count_inversions(events),
        duration_s=events[-1].emit_offset_s if events else 0.0,
        requested_out_of_order_rate=requested_out_of_order_rate,
        requested_late_rate=requested_late_rate,
    )


def count_inversions(events: Iterable[ScheduledEvent]) -> int:
    """Number of adjacent pairs arriving out of ``event_ts`` order.

    Used by tests and by the replay CLI's summary to report how disordered a
    plan actually is, rather than trusting that the requested injection rate
    was achieved.
    """
    seq = list(events)
    return sum(
        1
        for a, b in zip(seq, seq[1:])
        if b.tick.event_ts < a.tick.event_ts
    )
