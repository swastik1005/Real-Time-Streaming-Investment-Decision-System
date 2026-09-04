"""FastAPI surface over the global alert queue.

Report claim C-19: "a FastAPI server polls the queue to trigger downstream
agentic workflows." The Phase 0 audit found `fastapi` declared as a dependency
and never imported. This is the service that makes the claim true.

Routes (a subset of the full API contract; the rest land with their phases):

    GET  /health/pipeline      -> PipelineHealth
    GET  /alerts               -> DriftAlert[]   (peek, non-destructive)
    GET  /alerts/stream        -> SSE DriftAlert (destructive drain)
    POST /alerts/dispatch      -> escalate severity>=threshold to the workflow

**Peek vs. drain, deliberately split.** ``GET /alerts`` peeks: a dashboard
polling for display must not consume alerts, or two open browser tabs would
each see half of them. ``/alerts/stream`` and the dispatcher drain, because
they are the consumers that act on an alert exactly once.

**No silent fallbacks.** When the pipeline is not connected the health route
returns 503 with a reason rather than a cheerful default. A degraded system
must look degraded.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from typing import Callable

from fastapi import APIRouter, FastAPI, HTTPException, Query, Response
from fastapi.responses import StreamingResponse

from packages.schemas.alerts import DriftAlert, Severity
from packages.schemas.health import ComponentStatus, PipelineHealth
from services.ml.alerts.queue import GlobalAlertQueue

_LOG = logging.getLogger(__name__)

# How often the SSE generator checks the queue. Long enough not to spin a core,
# short enough that an alert reaches the dashboard promptly.
SSE_POLL_INTERVAL_S = 0.5
SSE_KEEPALIVE_EVERY = 20  # ticks between comment frames that hold the connection


class AlertService:
    """Wires the queue, a health provider, and an optional workflow dispatcher.

    Dependencies are injected rather than imported as module globals so the
    service is testable without a running pipeline — which is the only way it
    can be tested at all in an environment with no Kafka.
    """

    def __init__(
        self,
        queue: GlobalAlertQueue,
        *,
        health_provider: Callable[[], PipelineHealth] | None = None,
        workflow: Callable[[DriftAlert], None] | None = None,
        dispatch_threshold: Severity = Severity.ELEVATED,
        stream_max_idle_ticks: int | None = None,
    ) -> None:
        self.queue = queue
        self._health_provider = health_provider
        self._workflow = workflow
        self.dispatch_threshold = dispatch_threshold
        self.dispatched_total = 0
        # None in production: an SSE stream is meant to stay open indefinitely.
        # Tests set a finite value so the generator terminates -- without it a
        # test client blocks forever waiting on a stream that never ends.
        self.stream_max_idle_ticks = stream_max_idle_ticks

    def health(self) -> PipelineHealth:
        if self._health_provider is None:
            raise HTTPException(
                status_code=503,
                detail=(
                    "pipeline health unavailable: no health provider is wired. "
                    "The API is running but not attached to a pipeline."
                ),
            )
        return self._health_provider()

    def dispatch(self) -> list[DriftAlert]:
        """Drain alerts at or above the threshold and hand them to the workflow.

        Alerts below the threshold stay queued for the dashboard rather than
        being discarded — the dispatcher's job is escalation, not cleanup.
        """
        taken = self.queue.poll_by_severity(self.dispatch_threshold)
        if not taken:
            return []

        if self._workflow is None:
            # Do not silently swallow escalations. Put them back so they are
            # not lost, and say so.
            for alert in taken:
                self.queue.push(alert)
            raise HTTPException(
                status_code=503,
                detail=(
                    f"{len(taken)} alert(s) met the dispatch threshold but no "
                    f"agentic workflow is wired; they have been returned to the "
                    f"queue rather than dropped."
                ),
            )

        for alert in taken:
            self._workflow(alert)
            self.dispatched_total += 1
        return taken


def create_router(service: AlertService) -> APIRouter:
    router = APIRouter()

    @router.get("/health/pipeline", response_model=PipelineHealth)
    def health() -> PipelineHealth:
        h = service.health()
        if not h.kafka_connected:
            # A degraded system must look degraded, with the reason attached.
            raise HTTPException(
                status_code=503,
                detail={
                    "reason": "kafka_disconnected",
                    "message": "pipeline is not connected to Kafka; state may be stale",
                    "components": {k: v.value for k, v in h.components.items()},
                },
            )
        return h

    @router.get("/alerts", response_model=list[DriftAlert])
    def list_alerts(
        limit: int | None = Query(default=None, ge=1, le=1_000),
        severity: Severity | None = Query(default=None),
    ) -> list[DriftAlert]:
        """Non-destructive read, for dashboards and operators."""
        alerts = service.queue.peek(limit=limit)
        if severity is not None:
            alerts = [a for a in alerts if a.severity >= severity]
        return alerts

    @router.get("/alerts/stats")
    def alert_stats() -> dict:
        stats = service.queue.stats()
        return {
            "depth": stats.depth,
            "maxlen": stats.maxlen,
            "pushed_total": stats.pushed_total,
            "polled_total": stats.polled_total,
            # Surfaced explicitly: a non-zero value means alerts were lost.
            "dropped_total": stats.dropped_total,
            "has_lost_alerts": stats.has_lost_alerts,
            "is_saturated": stats.is_saturated,
            "dispatched_total": service.dispatched_total,
            "last_push_at": (
                stats.last_push_at.isoformat() if stats.last_push_at else None
            ),
        }

    @router.post("/alerts/dispatch", response_model=list[DriftAlert])
    def dispatch() -> list[DriftAlert]:
        return service.dispatch()

    @router.get("/alerts/stream")
    async def stream() -> StreamingResponse:
        """Server-sent events. Drains the queue as it emits."""

        async def generator() -> AsyncIterator[bytes]:
            idle = 0
            max_idle = service.stream_max_idle_ticks
            try:
                while True:
                    batch = service.queue.poll(limit=50)
                    if batch:
                        idle = 0
                        for alert in batch:
                            payload = alert.model_dump_json()
                            yield f"event: drift\ndata: {payload}\n\n".encode()
                    else:
                        idle += 1
                        if max_idle is not None and idle >= max_idle:
                            return
                        if idle % SSE_KEEPALIVE_EVERY == 0:
                            # Comment frame: keeps proxies from closing an idle
                            # connection without being mistaken for an alert.
                            yield b": keepalive\n\n"
                    await asyncio.sleep(SSE_POLL_INTERVAL_S)
            except asyncio.CancelledError:  # client disconnected
                _LOG.debug("SSE client disconnected")
                raise

        return StreamingResponse(
            generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",  # disable nginx buffering
            },
        )

    return router


def create_app(service: AlertService) -> FastAPI:
    app = FastAPI(
        title="Drift Alerts API",
        description="Polls the global alert queue and escalates drift events.",
        version="0.1.0",
    )
    app.include_router(create_router(service))
    return app
