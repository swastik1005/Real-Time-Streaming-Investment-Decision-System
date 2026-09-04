"""Global alert queue: a bounded, thread-safe deque of drift alerts.

Report claims C-18 (thread-safe deque with locking) and C-19 (polled by the
API to trigger agentic workflows).

Report §10.4 additionally states that centralising alerts here "eliminated the
race conditions that initially plagued our multi-agent setup". The Phase 0
audit found no such component existed, so that sentence described the debugging
history of code that was never written. This is that component, built to make
the claim true — and tested under 8-way concurrent load to show it.

**Threading model, chosen deliberately.** ``threading.Lock``, not
``asyncio.Lock``. Producers are the Pathway pipeline's consumer threads, which
are synchronous; the FastAPI reader is async but only touches the queue through
short non-blocking critical sections. An asyncio lock would not protect against
the synchronous producers at all — it only serialises coroutines on one event
loop — so it would look correct and provide nothing.

**Bounded, with a visible drop counter.** ``maxlen`` means a saturated queue
silently discards the *oldest* alerts. Silent loss is exactly the failure this
project audits elsewhere, so every eviction increments ``dropped_total``, which
is exported as a gauge and surfaced on the dashboard. A non-zero drop count
means alerts were lost and the system must say so.
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from dataclasses import dataclass
from datetime import datetime

from packages.schemas.alerts import DriftAlert, Severity
from packages.schemas.provenance import utcnow

_LOG = logging.getLogger(__name__)

DEFAULT_MAXLEN = 1_000


@dataclass(frozen=True, slots=True)
class QueueStats:
    """Queue gauges, exported to Prometheus in Phase 10."""

    depth: int
    maxlen: int
    pushed_total: int
    polled_total: int
    dropped_total: int
    last_push_at: datetime | None

    @property
    def is_saturated(self) -> bool:
        return self.depth >= self.maxlen

    @property
    def has_lost_alerts(self) -> bool:
        return self.dropped_total > 0


class GlobalAlertQueue:
    """Thread-safe bounded FIFO of drift alerts.

    Ordering is insertion order. Alerts are *not* reordered by severity: a
    caller that wants the most severe first can sort what it polls, but the
    queue must not silently starve low-severity alerts, which is what a
    priority queue would do under sustained load.
    """

    __slots__ = (
        "_queue",
        "_lock",
        "_maxlen",
        "_pushed",
        "_polled",
        "_dropped",
        "_last_push_at",
    )

    def __init__(self, maxlen: int = DEFAULT_MAXLEN) -> None:
        if maxlen < 1:
            raise ValueError(f"maxlen must be >= 1, got {maxlen}")
        self._queue: deque[DriftAlert] = deque(maxlen=maxlen)
        self._lock = threading.Lock()
        self._maxlen = maxlen
        self._pushed = 0
        self._polled = 0
        self._dropped = 0
        self._last_push_at: datetime | None = None

    # ------------------------------------------------------------------ #

    def push(self, alert: DriftAlert) -> bool:
        """Append one alert. Returns False if it displaced an older one.

        The return value is not decoration: a caller that ignores it and a
        queue that logs nothing is how alert loss becomes invisible.
        """
        with self._lock:
            evicted = len(self._queue) == self._maxlen
            self._queue.append(alert)
            self._pushed += 1
            self._last_push_at = utcnow()
            if evicted:
                self._dropped += 1

        if evicted:
            _LOG.warning(
                "alert queue saturated at maxlen=%d; oldest alert evicted "
                "(dropped_total=%d). Alerts are being lost — increase maxlen "
                "or drain the queue faster.",
                self._maxlen,
                self._dropped,
            )
        return not evicted

    def poll(self, limit: int | None = None) -> list[DriftAlert]:
        """Remove and return up to ``limit`` alerts, oldest first.

        Removal is atomic with respect to other pollers: two threads polling
        concurrently never receive the same alert.
        """
        if limit is not None and limit < 0:
            raise ValueError(f"limit must be >= 0, got {limit}")

        with self._lock:
            n = len(self._queue) if limit is None else min(limit, len(self._queue))
            out = [self._queue.popleft() for _ in range(n)]
            self._polled += n
        return out

    def peek(self, limit: int | None = None) -> list[DriftAlert]:
        """Return up to ``limit`` alerts *without* removing them."""
        if limit is not None and limit < 0:
            raise ValueError(f"limit must be >= 0, got {limit}")

        with self._lock:
            if limit is None:
                return list(self._queue)
            return list(self._queue)[:limit]

    def poll_by_severity(self, minimum: Severity) -> list[DriftAlert]:
        """Remove and return alerts at or above ``minimum`` severity.

        Used by the dispatcher, which escalates only serious events to the
        agentic workflow. Alerts below the threshold stay queued for the
        dashboard rather than being discarded.
        """
        with self._lock:
            keep: deque[DriftAlert] = deque(maxlen=self._maxlen)
            taken: list[DriftAlert] = []
            for alert in self._queue:
                if alert.severity >= minimum:
                    taken.append(alert)
                else:
                    keep.append(alert)
            self._queue = keep
            self._polled += len(taken)
        return taken

    # ------------------------------------------------------------------ #

    def __len__(self) -> int:
        with self._lock:
            return len(self._queue)

    @property
    def dropped_total(self) -> int:
        with self._lock:
            return self._dropped

    def stats(self) -> QueueStats:
        with self._lock:
            return QueueStats(
                depth=len(self._queue),
                maxlen=self._maxlen,
                pushed_total=self._pushed,
                polled_total=self._polled,
                dropped_total=self._dropped,
                last_push_at=self._last_push_at,
            )

    def clear(self) -> int:
        """Drop everything queued. Returns how many were discarded."""
        with self._lock:
            n = len(self._queue)
            self._queue.clear()
        return n
