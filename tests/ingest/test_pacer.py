"""Tests for the replay emission planner.

Covers claim C-07 (out-of-order and late arrivals) at the ingestion end: the
producer must be able to *generate* disorder deterministically before the
pipeline can be shown to survive it.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from services.ingest.pacer import ScheduledEvent, build_schedule, count_inversions
from tests.conftest import BASE_TS, make_ticks


class TestBaseline:
    """Behaviour with no fault injection."""

    def test_empty_input_yields_empty_schedule(self):
        assert build_schedule([]) == []

    def test_preserves_inter_arrival_gaps(self, ticks_factory):
        ticks = ticks_factory(5, interval_s=60.0)
        plan = build_schedule(ticks, speed_factor=1.0)

        offsets = [e.emit_offset_s for e in plan]
        assert offsets == pytest.approx([0.0, 60.0, 120.0, 180.0, 240.0])

    def test_speed_factor_compresses_gaps_proportionally(self, ticks_factory):
        ticks = ticks_factory(5, interval_s=60.0)
        plan = build_schedule(ticks, speed_factor=10.0)

        offsets = [e.emit_offset_s for e in plan]
        assert offsets == pytest.approx([0.0, 6.0, 12.0, 18.0, 24.0])

    def test_uneven_gaps_survive_compression(self, base_ts):
        """A fixed-interval emitter would flatten burstiness; this must not."""
        ticks = make_ticks(base_ts, 3, interval_s=10.0)
        # Push the third bar far out so the gap pattern is 10s then 300s.
        ticks[2] = ticks[2].model_copy(
            update={"event_ts": base_ts + timedelta(seconds=310)}
        )

        plan = build_schedule(ticks, speed_factor=10.0)
        offsets = [e.emit_offset_s for e in plan]

        assert offsets == pytest.approx([0.0, 1.0, 31.0])

    def test_no_injection_means_arrival_order_equals_event_order(self, ticks_factory):
        plan = build_schedule(ticks_factory(50), speed_factor=100.0)
        assert count_inversions(plan) == 0
        assert all(not e.out_of_order and not e.late for e in plan)

    def test_input_need_not_be_pre_sorted(self, ticks_factory):
        ticks = ticks_factory(10)
        plan = build_schedule(list(reversed(ticks)), speed_factor=1.0)

        emitted = [e.tick.event_ts for e in plan]
        assert emitted == sorted(emitted)


class TestDeterminism:
    """C-07's acceptance requires deterministic output under disorder."""

    def test_same_seed_produces_identical_plan(self, ticks_factory):
        ticks = ticks_factory(100)
        kwargs = dict(speed_factor=10.0, out_of_order_rate=0.05, late_rate=0.02, seed=42)

        a = build_schedule(ticks, **kwargs)
        b = build_schedule(ticks, **kwargs)

        assert [(e.emit_offset_s, e.tick.event_id) for e in a] == [
            (e.emit_offset_s, e.tick.event_id) for e in b
        ]

    def test_different_seed_produces_different_plan(self, ticks_factory):
        ticks = ticks_factory(100)
        kwargs = dict(speed_factor=10.0, out_of_order_rate=0.2, late_rate=0.1)

        a = build_schedule(ticks, seed=1, **kwargs)
        b = build_schedule(ticks, seed=2, **kwargs)

        assert [e.emit_offset_s for e in a] != [e.emit_offset_s for e in b]

    def test_event_ids_are_stable_across_runs(self, ticks_factory):
        """Replay safety depends on the id being a function of the event."""
        first = ticks_factory(20)
        second = ticks_factory(20)
        assert [t.event_id for t in first] == [t.event_id for t in second]


class TestInjection:
    """Out-of-order and late are distinct faults and must stay distinguishable."""

    def test_out_of_order_injection_creates_inversions(self, ticks_factory):
        ticks = ticks_factory(200, interval_s=1.0)
        plan = build_schedule(
            ticks, speed_factor=1.0, out_of_order_rate=0.20, seed=7
        )
        assert count_inversions(plan) > 0

    def test_out_of_order_displacement_is_bounded(self, ticks_factory):
        """Displacement is counted in event positions, so it is speed-invariant."""
        from services.ingest.pacer import OUT_OF_ORDER_MAX_SLOTS

        ticks = ticks_factory(200, interval_s=1.0)
        plan = build_schedule(ticks, speed_factor=1.0, out_of_order_rate=0.3, seed=11)

        arrival = {e.tick.event_id: i for i, e in enumerate(plan)}
        true_order = {
            t.event_id: i
            for i, t in enumerate(sorted(ticks, key=lambda t: t.event_ts))
        }

        slips = [
            arrival[e.tick.event_id] - true_order[e.tick.event_id]
            for e in plan
            if e.injected == "out_of_order"
        ]
        assert slips, "expected some out-of-order injections"
        # Allow a little slack: other displaced events shift neighbours too.
        assert max(slips) <= OUT_OF_ORDER_MAX_SLOTS + 3

    def test_late_events_are_displaced_further_than_out_of_order_ones(self, ticks_factory):
        """The two injections must stay distinguishable in strength."""
        from services.ingest.pacer import LATE_MIN_SLOTS, OUT_OF_ORDER_MAX_SLOTS

        assert LATE_MIN_SLOTS > OUT_OF_ORDER_MAX_SLOTS

        ticks = ticks_factory(200, interval_s=1.0)
        plan = build_schedule(ticks, speed_factor=1.0, late_rate=0.3, seed=13)

        arrival = {e.tick.event_id: i for i, e in enumerate(plan)}
        true_order = {
            t.event_id: i
            for i, t in enumerate(sorted(ticks, key=lambda t: t.event_ts))
        }

        late = [e for e in plan if e.late]
        assert late, "expected some late events at rate 0.3"
        slips = [arrival[e.tick.event_id] - true_order[e.tick.event_id] for e in late]
        assert max(slips) >= LATE_MIN_SLOTS

    def test_injected_intents_are_mutually_exclusive(self, ticks_factory):
        """One draw per event, so an event is never both kinds of fault."""
        plan = build_schedule(
            ticks_factory(300),
            speed_factor=10.0,
            out_of_order_rate=0.3,
            late_rate=0.3,
            seed=5,
        )
        assert all(e.injected in {"none", "out_of_order", "late"} for e in plan)
        assert not any(e.injected == "late" and e.injected == "out_of_order" for e in plan)
        # `late` intent and `late` flag agree exactly.
        assert all((e.injected == "late") == e.late for e in plan)

    def test_late_events_are_also_observed_out_of_order(self, ticks_factory):
        """Observation and intent are different things and must not be conflated.

        An event delayed beyond the lateness budget necessarily arrives after
        events with later timestamps, so it is genuinely out of order too.
        Asserting mutual exclusivity on the *observed* flag would be wrong.
        """
        plan = build_schedule(
            ticks_factory(300, interval_s=10.0),
            speed_factor=1.0,
            late_rate=0.2,
            seed=5,
        )
        late_events = [e for e in plan if e.late]
        assert late_events
        assert any(e.out_of_order for e in late_events)

    def test_injection_never_mutates_event_ts(self, ticks_factory):
        """Only *arrival* is perturbed. Rewriting event_ts would fake the data."""
        ticks = ticks_factory(100)
        original = {t.event_id: t.event_ts for t in ticks}

        plan = build_schedule(
            ticks, speed_factor=5.0, out_of_order_rate=0.3, late_rate=0.2, seed=3
        )

        for ev in plan:
            assert ev.tick.event_ts == original[ev.tick.event_id]

    def test_injected_rates_track_requested_rates(self, ticks_factory):
        """Guards against an off-by-one in the branch thresholds.

        Asserted on `injected` (intent) rather than `out_of_order` (observation),
        because observed disorder also includes events displaced by *other*
        events' delays and so legitimately exceeds the requested rate.
        """
        n = 4000
        plan = build_schedule(
            ticks_factory(n, interval_s=1.0),
            speed_factor=1.0,
            out_of_order_rate=0.10,
            late_rate=0.05,
            seed=99,
        )

        assert sum(e.injected == "late" for e in plan) / n == pytest.approx(0.05, abs=0.015)
        assert sum(e.injected == "out_of_order" for e in plan) / n == pytest.approx(
            0.10, abs=0.015
        )


class TestValidation:
    """Bad configuration must fail at the boundary, not silently degrade."""

    @pytest.mark.parametrize("speed", [0.0, -1.0])
    def test_rejects_non_positive_speed(self, ticks_factory, speed):
        with pytest.raises(ValueError, match="speed_factor"):
            build_schedule(ticks_factory(3), speed_factor=speed)

    @pytest.mark.parametrize(
        "kwargs, match",
        [
            ({"out_of_order_rate": 1.5}, "out_of_order_rate"),
            ({"out_of_order_rate": -0.1}, "out_of_order_rate"),
            ({"late_rate": 1.5}, "late_rate"),
            ({"late_rate": -0.1}, "late_rate"),
        ],
    )
    def test_rejects_out_of_range_rates(self, ticks_factory, kwargs, match):
        with pytest.raises(ValueError, match=match):
            build_schedule(ticks_factory(3), **kwargs)

    def test_rejects_combined_rates_above_one(self, ticks_factory):
        with pytest.raises(ValueError, match="<= 1.0"):
            build_schedule(ticks_factory(3), out_of_order_rate=0.7, late_rate=0.7)



class TestProperties:
    """Property-based invariants that must hold for any valid configuration."""

    @settings(max_examples=60, deadline=None)
    @given(
        n=st.integers(min_value=1, max_value=120),
        speed=st.floats(min_value=0.1, max_value=100.0, allow_nan=False),
        ooo=st.floats(min_value=0.0, max_value=0.45),
        late=st.floats(min_value=0.0, max_value=0.45),
        seed=st.integers(min_value=0, max_value=10_000),
    )
    def test_plan_is_sorted_and_complete(self, n, speed, ooo, late, seed):
        ticks = make_ticks(BASE_TS, n)
        plan = build_schedule(
            ticks,
            speed_factor=speed,
            out_of_order_rate=ooo,
            late_rate=late,
            seed=seed,
        )

        # Every event appears exactly once.
        assert len(plan) == n
        assert {e.tick.event_id for e in plan} == {t.event_id for t in ticks}

        # Arrival plan is sorted and causal.
        offsets = [e.emit_offset_s for e in plan]
        assert offsets == sorted(offsets)
        assert all(o >= 0.0 for o in offsets)

    @settings(max_examples=40, deadline=None)
    @given(seed=st.integers(min_value=0, max_value=5_000))
    def test_zero_rates_never_inject(self, seed):
        plan = build_schedule(
            make_ticks(BASE_TS, 40),
            speed_factor=2.0,
            out_of_order_rate=0.0,
            late_rate=0.0,
            seed=seed,
        )
        assert count_inversions(plan) == 0


class TestCountInversions:
    def test_counts_zero_for_ordered_sequence(self, ticks_factory):
        plan = build_schedule(ticks_factory(10))
        assert count_inversions(plan) == 0

    def test_counts_adjacent_inversions(self, ticks_factory):
        ticks = ticks_factory(3)
        # Hand-build a plan whose arrival order reverses two events.
        plan = [
            ScheduledEvent(0.0, ticks[0]),
            ScheduledEvent(1.0, ticks[2]),
            ScheduledEvent(2.0, ticks[1]),
        ]
        assert count_inversions(plan) == 1


class TestGapClamping:
    """max_gap_s collapses overnight/weekend dead time in multi-day replays."""

    def test_default_preserves_gaps_exactly(self, base_ts):
        ticks = make_ticks(base_ts, 3, interval_s=10.0)
        ticks[2] = ticks[2].model_copy(
            update={"event_ts": base_ts + timedelta(seconds=3610)}
        )
        plan = build_schedule(ticks, speed_factor=1.0, max_gap_s=None)
        assert [e.emit_offset_s for e in plan] == pytest.approx([0.0, 10.0, 3610.0])

    def test_clamp_collapses_long_gaps_only(self, base_ts):
        ticks = make_ticks(base_ts, 3, interval_s=10.0)
        ticks[2] = ticks[2].model_copy(
            update={"event_ts": base_ts + timedelta(seconds=3610)}
        )
        plan = build_schedule(ticks, speed_factor=1.0, max_gap_s=30.0)
        # First gap (10s) is under the clamp and survives; second is capped.
        assert [e.emit_offset_s for e in plan] == pytest.approx([0.0, 10.0, 40.0])

    def test_clamp_never_reorders_events(self, ticks_factory):
        plan = build_schedule(ticks_factory(50), speed_factor=1.0, max_gap_s=1.0)
        assert count_inversions(plan) == 0

    def test_rejects_non_positive_clamp(self, ticks_factory):
        with pytest.raises(ValueError, match="max_gap_s"):
            build_schedule(ticks_factory(3), max_gap_s=0.0)


class TestInjectionHonesty:
    """The out_of_order flag must describe the stream, not the request.

    Regression guard for a real defect: when event spacing exceeds the lateness
    budget, the delay gets clamped below what is needed to overtake, so events
    were being flagged out-of-order while arriving in perfect order.
    """

    def test_injection_works_at_any_replay_speed(self, ticks_factory):
        """Position-based displacement is invariant to speed_factor.

        The wall-clock formulation it replaced was not: at high speed a fixed
        delay pushed events days behind the watermark in event time, so the
        pipeline dropped every injected event however generous its budget.
        """
        ticks = ticks_factory(200, interval_s=60.0)
        counts = {
            speed: sum(
                e.injected == "out_of_order"
                for e in build_schedule(
                    ticks, speed_factor=speed, out_of_order_rate=0.3, seed=17
                )
            )
            for speed in (1.0, 100.0, 50_000.0)
        }
        assert len(set(counts.values())) == 1, f"injection varied with speed: {counts}"
        assert all(c > 0 for c in counts.values())

    def test_tail_event_cannot_be_reordered(self, ticks_factory):
        """The only remaining unreachable case: nothing later to overtake.

        Checked on the event that is last in *event_ts* order, not last in
        arrival order -- the latter is often a displaced event from earlier.
        """
        ticks = ticks_factory(5, interval_s=60.0)
        plan = build_schedule(
            ticks, speed_factor=1.0, out_of_order_rate=1.0, seed=3
        )
        last_id = max(ticks, key=lambda t: t.event_ts).event_id
        tail = next(e for e in plan if e.tick.event_id == last_id)
        assert tail.injected != "out_of_order"

    def test_every_flagged_event_actually_arrives_out_of_order(self, ticks_factory):
        """A flagged event must be overtaken by some later-event_ts event."""
        plan = build_schedule(
            ticks_factory(300, interval_s=10.0),
            speed_factor=1.0,
            out_of_order_rate=0.3,
            seed=23,
        )
        flagged = [i for i, e in enumerate(plan) if e.out_of_order]
        assert flagged, "expected some flagged events"
        for i in flagged:
            earlier_arrivals = plan[:i]
            assert any(
                e.tick.event_ts > plan[i].tick.event_ts for e in earlier_arrivals
            ), f"event at arrival index {i} flagged out_of_order but nothing overtook it"


class TestScheduleStats:
    """Shortfall must be visible, not swallowed."""

    def test_reports_shortfall_when_under_delivered(self, ticks_factory):
        """Only the stream tail can now fail to be reordered."""
        from services.ingest.pacer import schedule_stats

        plan = build_schedule(
            ticks_factory(3, interval_s=60.0),
            speed_factor=1.0,
            out_of_order_rate=1.0,
            seed=17,
        )
        stats = schedule_stats(plan, requested_out_of_order_rate=1.0)
        assert stats.achieved_out_of_order_rate < 1.0

    def test_no_shortfall_when_delivered(self, ticks_factory):
        from services.ingest.pacer import schedule_stats

        plan = build_schedule(
            ticks_factory(400, interval_s=10.0),
            speed_factor=1.0,
            out_of_order_rate=0.2,
            seed=31,
        )
        stats = schedule_stats(plan, requested_out_of_order_rate=0.2)

        assert stats.achieved_out_of_order_rate == pytest.approx(0.2, abs=0.05)
        assert stats.out_of_order_shortfall is False
        assert "under-delivered" not in stats.render()

    def test_no_shortfall_flagged_when_none_requested(self, ticks_factory):
        from services.ingest.pacer import schedule_stats

        plan = build_schedule(ticks_factory(50))
        assert schedule_stats(plan).out_of_order_shortfall is False
