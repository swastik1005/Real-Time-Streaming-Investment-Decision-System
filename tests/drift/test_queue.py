"""Tests for the global alert queue, including concurrent load.

Claim C-18, and report §10.4's assertion that this component "eliminated the
race conditions that initially plagued our multi-agent setup". The Phase 0
audit found the component did not exist. These tests are what make the sentence
defensible: alerts must be neither lost nor duplicated under concurrent
producers and consumers.
"""

from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

import pytest

from packages.schemas.alerts import DriftAlert, DriftWindow, Severity
from services.ml.alerts.queue import GlobalAlertQueue

BASE = datetime(2026, 8, 28, 13, 30, tzinfo=timezone.utc)


def make_alert(i: int = 0, severity: Severity = Severity.LOW) -> DriftAlert:
    return DriftAlert(
        symbol=f"SYM{i % 5}",
        detected_at=BASE + timedelta(seconds=i),
        severity=severity,
        kl=0.2,
        ks_stat=0.3,
        p_value=0.001,
        window=DriftWindow(start=BASE, end=BASE + timedelta(seconds=300), size=300),
        residual_snapshot=[0.1, 0.2],
        model_version="hat-v1",
    )


class TestBasicOperations:
    def test_push_then_poll_returns_in_fifo_order(self):
        q = GlobalAlertQueue()
        alerts = [make_alert(i) for i in range(5)]
        for a in alerts:
            q.push(a)

        got = q.poll()
        assert [a.alert_id for a in got] == [a.alert_id for a in alerts]

    def test_poll_respects_limit(self):
        q = GlobalAlertQueue()
        for i in range(10):
            q.push(make_alert(i))

        assert len(q.poll(limit=3)) == 3
        assert len(q) == 7

    def test_poll_removes_but_peek_does_not(self):
        q = GlobalAlertQueue()
        q.push(make_alert(1))

        assert len(q.peek()) == 1
        assert len(q) == 1
        assert len(q.poll()) == 1
        assert len(q) == 0

    def test_poll_on_empty_queue_returns_empty_list(self):
        assert GlobalAlertQueue().poll() == []

    def test_clear_reports_how_many_were_discarded(self):
        q = GlobalAlertQueue()
        for i in range(4):
            q.push(make_alert(i))
        assert q.clear() == 4
        assert len(q) == 0

    def test_rejects_invalid_maxlen(self):
        with pytest.raises(ValueError, match="maxlen"):
            GlobalAlertQueue(maxlen=0)

    def test_rejects_negative_limit(self):
        q = GlobalAlertQueue()
        with pytest.raises(ValueError, match="limit"):
            q.poll(limit=-1)


class TestSaturation:
    """A full queue loses alerts; that must be counted, not silent."""

    def test_push_returns_false_when_it_evicts(self):
        q = GlobalAlertQueue(maxlen=2)
        assert q.push(make_alert(1)) is True
        assert q.push(make_alert(2)) is True
        assert q.push(make_alert(3)) is False

    def test_dropped_total_counts_evictions(self):
        q = GlobalAlertQueue(maxlen=3)
        for i in range(10):
            q.push(make_alert(i))

        assert len(q) == 3
        assert q.dropped_total == 7
        assert q.stats().has_lost_alerts is True

    def test_oldest_is_evicted_first(self):
        q = GlobalAlertQueue(maxlen=2)
        a, b, c = make_alert(1), make_alert(2), make_alert(3)
        for alert in (a, b, c):
            q.push(alert)

        assert [x.alert_id for x in q.poll()] == [b.alert_id, c.alert_id]

    def test_clean_queue_reports_no_loss(self):
        q = GlobalAlertQueue(maxlen=10)
        for i in range(5):
            q.push(make_alert(i))
        assert q.stats().has_lost_alerts is False

    def test_saturation_flag(self):
        q = GlobalAlertQueue(maxlen=2)
        q.push(make_alert(1))
        assert q.stats().is_saturated is False
        q.push(make_alert(2))
        assert q.stats().is_saturated is True


class TestSeverityPolling:
    def test_takes_only_at_or_above_threshold(self):
        q = GlobalAlertQueue()
        q.push(make_alert(1, Severity.LOW))
        q.push(make_alert(2, Severity.ELEVATED))
        q.push(make_alert(3, Severity.CRITICAL))

        taken = q.poll_by_severity(Severity.ELEVATED)
        assert {a.severity for a in taken} == {Severity.ELEVATED, Severity.CRITICAL}

    def test_leaves_low_severity_queued_rather_than_discarding(self):
        """The dashboard still needs the alerts the dispatcher skipped."""
        q = GlobalAlertQueue()
        q.push(make_alert(1, Severity.LOW))
        q.push(make_alert(2, Severity.CRITICAL))

        q.poll_by_severity(Severity.CRITICAL)
        remaining = q.poll()
        assert len(remaining) == 1
        assert remaining[0].severity is Severity.LOW

    def test_preserves_order_of_remaining(self):
        q = GlobalAlertQueue()
        lows = [make_alert(i, Severity.LOW) for i in range(3)]
        for a in lows:
            q.push(a)
        q.push(make_alert(99, Severity.CRITICAL))

        q.poll_by_severity(Severity.CRITICAL)
        assert [a.alert_id for a in q.poll()] == [a.alert_id for a in lows]

    def test_severity_ordering(self):
        assert Severity.CRITICAL >= Severity.ELEVATED
        assert Severity.ELEVATED >= Severity.LOW
        assert Severity.CRITICAL > Severity.LOW
        assert not (Severity.LOW > Severity.CRITICAL)


class TestConcurrency:
    """8 threads hammering the queue: no alert lost, none duplicated.

    This is the acceptance criterion for C-18. A queue without locking would
    pass every single-threaded test above and fail here.
    """

    THREADS = 8
    PER_THREAD = 500

    def test_concurrent_producers_lose_nothing(self):
        total = self.THREADS * self.PER_THREAD
        q = GlobalAlertQueue(maxlen=total)
        barrier = threading.Barrier(self.THREADS)

        def produce(worker: int) -> None:
            barrier.wait()  # maximise contention
            for i in range(self.PER_THREAD):
                q.push(make_alert(worker * self.PER_THREAD + i))

        threads = [
            threading.Thread(target=produce, args=(w,)) for w in range(self.THREADS)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert q.stats().pushed_total == total
        assert q.dropped_total == 0
        assert len(q.poll()) == total

    def test_concurrent_consumers_never_receive_the_same_alert(self):
        total = self.THREADS * self.PER_THREAD
        q = GlobalAlertQueue(maxlen=total)
        for i in range(total):
            q.push(make_alert(i))

        collected: list[list[DriftAlert]] = []
        lock = threading.Lock()
        barrier = threading.Barrier(self.THREADS)

        def consume() -> None:
            mine: list[DriftAlert] = []
            barrier.wait()
            while True:
                batch = q.poll(limit=17)  # odd size to desynchronise workers
                if not batch:
                    break
                mine.extend(batch)
            with lock:
                collected.append(mine)

        threads = [threading.Thread(target=consume) for _ in range(self.THREADS)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        flat = [a for batch in collected for a in batch]
        ids = [a.alert_id for a in flat]

        assert len(flat) == total, f"lost alerts: got {len(flat)} of {total}"
        assert len(set(ids)) == total, "an alert was delivered to two consumers"
        assert len(q) == 0

    def test_mixed_producers_and_consumers_conserve_alerts(self):
        """Every alert pushed is either consumed or still queued — none vanish."""
        produced = self.THREADS * self.PER_THREAD
        q = GlobalAlertQueue(maxlen=produced)
        consumed: list[DriftAlert] = []
        lock = threading.Lock()
        done = threading.Event()

        def produce(worker: int) -> None:
            for i in range(self.PER_THREAD):
                q.push(make_alert(worker * self.PER_THREAD + i))

        def consume() -> None:
            mine: list[DriftAlert] = []
            while not done.is_set():
                mine.extend(q.poll(limit=13))
            mine.extend(q.poll())  # final drain after producers finished
            with lock:
                consumed.extend(mine)

        producers = [
            threading.Thread(target=produce, args=(w,)) for w in range(self.THREADS // 2)
        ]
        consumers = [threading.Thread(target=consume) for _ in range(self.THREADS // 2)]

        for t in consumers:
            t.start()
        for t in producers:
            t.start()
        for t in producers:
            t.join()
        done.set()
        for t in consumers:
            t.join()

        expected = (self.THREADS // 2) * self.PER_THREAD
        leftover = q.poll()
        ids = [a.alert_id for a in consumed] + [a.alert_id for a in leftover]

        assert len(ids) == expected, f"conservation violated: {len(ids)} != {expected}"
        assert len(set(ids)) == expected, "duplicate delivery under mixed load"

    def test_stats_are_consistent_under_load(self):
        q = GlobalAlertQueue(maxlen=100)

        def worker() -> None:
            for i in range(200):
                q.push(make_alert(i))
                q.poll(limit=1)
                q.stats()

        threads = [threading.Thread(target=worker) for _ in range(self.THREADS)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        stats = q.stats()
        # Conservation: everything pushed was polled, dropped, or is resident.
        assert stats.pushed_total == self.THREADS * 200
        assert stats.polled_total + stats.dropped_total + stats.depth == stats.pushed_total
