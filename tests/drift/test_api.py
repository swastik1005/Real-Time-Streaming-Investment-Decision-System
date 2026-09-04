"""Tests for the alert API surface.

Claim C-19. Also exercises the "no silent fallbacks" ground rule: an
unavailable dependency must produce a 503 with a reason, and an escalation
that cannot be delivered must be returned to the queue rather than dropped.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from packages.schemas.alerts import DriftAlert, DriftWindow, Severity
from packages.schemas.events import DataSource
from packages.schemas.health import ComponentStatus, PipelineHealth
from services.api.alerts import AlertService, create_app
from services.ml.alerts.queue import GlobalAlertQueue

BASE = datetime(2026, 8, 28, 13, 30, tzinfo=timezone.utc)


def make_alert(i: int = 0, severity: Severity = Severity.LOW) -> DriftAlert:
    return DriftAlert(
        symbol=f"SYM{i}",
        detected_at=BASE + timedelta(seconds=i),
        severity=severity,
        kl=0.5,
        ks_stat=0.4,
        p_value=1e-6,
        window=DriftWindow(start=BASE, end=BASE + timedelta(seconds=300), size=300),
        residual_snapshot=[0.1, -0.2, 0.3],
        model_version="hat-v1",
    )


def healthy() -> PipelineHealth:
    return PipelineHealth(
        data_source=DataSource.REPLAY,
        speed_factor=10.0,
        kafka_connected=True,
        components={"kafka": ComponentStatus.UP, "pipeline": ComponentStatus.UP},
    )


def disconnected() -> PipelineHealth:
    return PipelineHealth(
        data_source=DataSource.REPLAY,
        kafka_connected=False,
        components={"kafka": ComponentStatus.DOWN, "pipeline": ComponentStatus.DEGRADED},
    )


@pytest.fixture
def queue() -> GlobalAlertQueue:
    return GlobalAlertQueue(maxlen=100)


class TestListAlerts:
    def test_returns_queued_alerts(self, queue):
        for i in range(3):
            queue.push(make_alert(i))
        client = TestClient(create_app(AlertService(queue)))

        body = client.get("/alerts").json()
        assert len(body) == 3
        assert body[0]["symbol"] == "SYM0"

    def test_is_non_destructive(self, queue):
        """Two dashboards polling must not each see half the alerts."""
        queue.push(make_alert(1))
        client = TestClient(create_app(AlertService(queue)))

        assert len(client.get("/alerts").json()) == 1
        assert len(client.get("/alerts").json()) == 1
        assert len(queue) == 1

    def test_respects_limit(self, queue):
        for i in range(10):
            queue.push(make_alert(i))
        client = TestClient(create_app(AlertService(queue)))
        assert len(client.get("/alerts?limit=4").json()) == 4

    def test_filters_by_severity(self, queue):
        queue.push(make_alert(1, Severity.LOW))
        queue.push(make_alert(2, Severity.CRITICAL))
        client = TestClient(create_app(AlertService(queue)))

        body = client.get("/alerts?severity=elevated").json()
        assert len(body) == 1
        assert body[0]["severity"] == "critical"

    def test_empty_queue_returns_empty_list_not_an_error(self, queue):
        client = TestClient(create_app(AlertService(queue)))
        assert client.get("/alerts").json() == []

    def test_rejects_out_of_range_limit(self, queue):
        client = TestClient(create_app(AlertService(queue)))
        assert client.get("/alerts?limit=0").status_code == 422

    def test_alert_payload_carries_its_evidence(self, queue):
        queue.push(make_alert(1, Severity.CRITICAL))
        client = TestClient(create_app(AlertService(queue)))

        alert = client.get("/alerts").json()[0]
        for field in ("kl", "ks_stat", "p_value", "window", "residual_snapshot",
                      "model_version", "status", "alert_id"):
            assert field in alert, f"missing evidence field: {field}"
        assert alert["status"] == "pending"


class TestHealth:
    def test_returns_health_when_connected(self, queue):
        client = TestClient(create_app(AlertService(queue, health_provider=healthy)))
        r = client.get("/health/pipeline")
        assert r.status_code == 200
        assert r.json()["data_source"] == "replay"

    def test_503_with_reason_when_kafka_is_down(self, queue):
        """A degraded system must look degraded, not serve a cheerful default."""
        client = TestClient(
            create_app(AlertService(queue, health_provider=disconnected))
        )
        r = client.get("/health/pipeline")

        assert r.status_code == 503
        detail = r.json()["detail"]
        assert detail["reason"] == "kafka_disconnected"
        assert detail["components"]["kafka"] == "down"

    def test_503_when_no_provider_is_wired(self, queue):
        client = TestClient(create_app(AlertService(queue)))
        r = client.get("/health/pipeline")
        assert r.status_code == 503
        assert "not attached to a pipeline" in r.json()["detail"]

    def test_unmeasured_metrics_are_null_not_zero(self, queue):
        """null renders as an em dash; zero would be a lie."""
        client = TestClient(create_app(AlertService(queue, health_provider=healthy)))
        body = client.get("/health/pipeline").json()
        assert body["llm_p95_ms"] is None
        assert body["ingest_rate"] is None


class TestDispatch:
    def test_escalates_only_at_or_above_threshold(self, queue):
        seen: list[DriftAlert] = []
        queue.push(make_alert(1, Severity.LOW))
        queue.push(make_alert(2, Severity.CRITICAL))

        service = AlertService(queue, workflow=seen.append)
        client = TestClient(create_app(service))

        dispatched = client.post("/alerts/dispatch").json()
        assert len(dispatched) == 1
        assert len(seen) == 1
        assert seen[0].severity is Severity.CRITICAL

    def test_leaves_sub_threshold_alerts_queued(self, queue):
        queue.push(make_alert(1, Severity.LOW))
        queue.push(make_alert(2, Severity.CRITICAL))

        client = TestClient(create_app(AlertService(queue, workflow=lambda a: None)))
        client.post("/alerts/dispatch")

        remaining = client.get("/alerts").json()
        assert len(remaining) == 1
        assert remaining[0]["severity"] == "low"

    def test_dispatch_is_destructive_for_escalated_alerts(self, queue):
        queue.push(make_alert(1, Severity.CRITICAL))
        client = TestClient(create_app(AlertService(queue, workflow=lambda a: None)))

        assert len(client.post("/alerts/dispatch").json()) == 1
        assert client.post("/alerts/dispatch").json() == []

    def test_unwired_workflow_returns_alerts_to_the_queue(self, queue):
        """An escalation that cannot be delivered must not vanish."""
        queue.push(make_alert(1, Severity.CRITICAL))
        client = TestClient(create_app(AlertService(queue)))  # no workflow

        r = client.post("/alerts/dispatch")
        assert r.status_code == 503
        assert "returned to the queue" in r.json()["detail"]
        assert len(queue) == 1, "alert was lost when the workflow was unavailable"

    def test_empty_queue_dispatches_nothing_without_error(self, queue):
        client = TestClient(create_app(AlertService(queue, workflow=lambda a: None)))
        assert client.post("/alerts/dispatch").json() == []

    def test_counts_dispatches(self, queue):
        for i in range(3):
            queue.push(make_alert(i, Severity.CRITICAL))
        service = AlertService(queue, workflow=lambda a: None)
        client = TestClient(create_app(service))

        client.post("/alerts/dispatch")
        assert client.get("/alerts/stats").json()["dispatched_total"] == 3


class TestStats:
    def test_surfaces_dropped_alerts(self, queue):
        small = GlobalAlertQueue(maxlen=2)
        for i in range(5):
            small.push(make_alert(i))
        client = TestClient(create_app(AlertService(small)))

        stats = client.get("/alerts/stats").json()
        assert stats["dropped_total"] == 3
        assert stats["has_lost_alerts"] is True
        assert stats["is_saturated"] is True

    def test_clean_queue_reports_no_loss(self, queue):
        queue.push(make_alert(1))
        client = TestClient(create_app(AlertService(queue)))
        stats = client.get("/alerts/stats").json()
        assert stats["dropped_total"] == 0
        assert stats["has_lost_alerts"] is False

    def test_last_push_is_null_before_any_push(self, queue):
        client = TestClient(create_app(AlertService(queue)))
        assert client.get("/alerts/stats").json()["last_push_at"] is None


class TestStream:
    def test_emits_queued_alerts_as_sse(self, queue):
        queue.push(make_alert(1, Severity.CRITICAL))
        # Bounded idle so the generator terminates; in production the stream is
        # meant to stay open indefinitely.
        client = TestClient(create_app(AlertService(queue, stream_max_idle_ticks=2)))

        with client.stream("GET", "/alerts/stream") as response:
            assert response.status_code == 200
            assert "text/event-stream" in response.headers["content-type"]
            body = "".join(response.iter_text())

        assert "event: drift" in body
        assert "SYM1" in body

    def test_stream_drains_the_queue(self, queue):
        queue.push(make_alert(1, Severity.CRITICAL))
        client = TestClient(create_app(AlertService(queue, stream_max_idle_ticks=2)))

        with client.stream("GET", "/alerts/stream") as response:
            "".join(response.iter_text())

        assert len(queue) == 0

    def test_idle_stream_terminates_without_emitting_alerts(self, queue):
        client = TestClient(create_app(AlertService(queue, stream_max_idle_ticks=2)))
        with client.stream("GET", "/alerts/stream") as response:
            body = "".join(response.iter_text())
        assert "event: drift" not in body
