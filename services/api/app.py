"""The API: owns the pipeline, serves state, streams events, drives analysis.

One process runs the whole local profile: the pipeline consumer on a background
thread, the REST/SSE surface, and the analysis workflow.

Two rules are enforced at this boundary because it is the last place before the
UI:

* **Never invent a number.** Anything not yet measured is ``None``, which the
  dashboard renders as an em dash. Zero is a legitimate reading for most of
  these counters, so using it for "unknown" would make a dead pipeline
  indistinguishable from a quiet one.
* **A degraded system looks degraded.** If the bus is unreachable the health
  route returns 503 with the reason; the dashboard shows the active adapters
  and a banner when the LLM has failed over or is in offline mode.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections import deque
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse, StreamingResponse

from packages.schemas.alerts import DriftAlert, Severity
from packages.schemas.provenance import utcnow
from services.config import Settings, build_document_db, build_event_bus, get_settings
from services.db.local_store import ALERTS, RESIDUALS, UNIVERSES
from services.ml.alerts.queue import GlobalAlertQueue
from services.ml.drift.sliding_window_detector import DetectorConfig
from services.pipeline.runner import PipelineRunner

_LOG = logging.getLogger("api")

# Recent-history ring buffers for the dashboard. Bounded so a long demo cannot
# grow memory without limit; durable history lives in the document store.
FEATURE_RING = 400
RESIDUAL_RING = 800
SSE_POLL_S = 0.4


class AppState:
    """Everything the routes read. Built once at startup."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.started_at = time.monotonic()
        self.bus = build_event_bus(settings)
        self.store = build_document_db(settings)
        self.alert_queue = GlobalAlertQueue(maxlen=2000)

        self.features: dict[str, deque] = {}
        self.residuals: dict[str, deque] = {}
        self.recent_alerts: deque[DriftAlert] = deque(maxlen=200)
        self._alert_fanout: list[asyncio.Queue] = []
        self._lock = threading.Lock()

        self.bus.create_topic(settings.topic_ticks, partitions=settings.bus_partitions)

        self.runner = PipelineRunner(
            self.bus,
            topic=settings.topic_ticks,
            detector_config=DetectorConfig(
                window_size=settings.drift_window_size,
                cooldown_ticks=settings.drift_cooldown_ticks,
            ),
            alert_queue=self.alert_queue,
            horizon=settings.hat_horizon,
            min_samples=settings.hat_min_samples,
            allowed_lateness_s=settings.allowed_lateness_s,
            on_feature=self._on_feature,
            on_residual=self._on_residual,
            on_alert=self._on_alert,
        )

        self._llm_router = None
        self._thread: threading.Thread | None = None
        self.analysis_runs: dict[str, dict] = {}

    # -- pipeline callbacks ------------------------------------------- #

    def _on_feature(self, fv) -> None:
        with self._lock:
            self.features.setdefault(fv.symbol, deque(maxlen=FEATURE_RING)).append(
                fv.to_dict()
            )

    def _on_residual(self, r) -> None:
        doc = {
            "type": "residual",
            "symbol": r.symbol,
            "ts": r.label_ts.isoformat(),
            "predicted_at": r.predicted_at.isoformat(),
            "predicted": r.predicted,
            "actual": r.actual,
            "residual": r.residual,
            "model_version": r.model_version,
        }
        with self._lock:
            self.residuals.setdefault(r.symbol, deque(maxlen=RESIDUAL_RING)).append(doc)
        try:
            self.store.insert(RESIDUALS, doc)
        except Exception as exc:  # noqa: BLE001
            _LOG.warning("could not persist residual: %s", exc)

    def _on_alert(self, alert: DriftAlert) -> None:
        with self._lock:
            self.recent_alerts.appendleft(alert)
        try:
            self.store.insert(ALERTS, json.loads(alert.model_dump_json()))
        except Exception as exc:  # noqa: BLE001
            _LOG.warning("could not persist alert: %s", exc)
        for q in list(self._alert_fanout):
            try:
                q.put_nowait(alert)
            except asyncio.QueueFull:
                pass

    # -- lifecycle ---------------------------------------------------- #

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self.runner.run_forever, name="pipeline", daemon=True
        )
        self._thread.start()
        _LOG.info("pipeline thread started")

    def stop(self) -> None:
        self.runner.stop()
        if self._thread:
            self._thread.join(timeout=5)
        self.store.close()
        self.bus.close()

    @property
    def llm(self):
        """Built lazily so a missing API key only breaks the analysis route."""
        if self._llm_router is None:
            from services.llm.router import LLMRouter

            self._llm_router = LLMRouter.from_settings(self.settings)
        return self._llm_router

    def subscribe_alerts(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=100)
        self._alert_fanout.append(q)
        return q

    def unsubscribe_alerts(self, q: asyncio.Queue) -> None:
        if q in self._alert_fanout:
            self._alert_fanout.remove(q)

    def snapshot_features(self, symbol: str, limit: int) -> list[dict]:
        with self._lock:
            return list(self.features.get(symbol, []))[-limit:]

    def snapshot_residuals(self, symbol: str | None, limit: int) -> list[dict]:
        with self._lock:
            if symbol:
                return list(self.residuals.get(symbol, []))[-limit:]
            merged: list[dict] = []
            for dq in self.residuals.values():
                merged.extend(dq)
        merged.sort(key=lambda d: d["ts"])
        return merged[-limit:]


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        state = AppState(settings)
        app.state.ctx = state
        state.start()
        yield
        state.stop()

    app = FastAPI(title="Investment Intelligence API", version="1.0.0", lifespan=lifespan)

    # The dashboard is served from a different port (3000) than the API (8000),
    # so every fetch is cross-origin. Scoped to the dashboard's loopback
    # origins rather than "*": this process exposes report downloads and an
    # analysis trigger, and a wildcard would let any page a developer happens
    # to have open drive them.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            f"http://{settings.api_host}:{settings.web_port}",
            f"http://localhost:{settings.web_port}",
            f"http://127.0.0.1:{settings.web_port}",
        ],
        allow_methods=["GET", "POST"],
        allow_headers=["*"],
    )

    def ctx() -> AppState:
        return app.state.ctx

    # ------------------------------------------------------------------ #
    # Health
    # ------------------------------------------------------------------ #

    @app.get("/health")
    def health() -> dict:
        c = ctx()
        bus_health = c.bus.health()
        snap = c.runner.snapshot()
        stats = snap["stats"]

        llm_stats = c._llm_router.stats if c._llm_router else None
        components = {
            "bus": "up" if bus_health.connected else "down",
            "pipeline": "up" if stats["events_processed"] > 0 else "degraded",
            "store": "up",
        }

        return {
            "status": "ok" if bus_health.connected else "degraded",
            "uptime_s": round(time.monotonic() - c.started_at, 1),
            "adapters": c.settings.adapter_summary(),
            "bus": {
                "adapter": bus_health.adapter.value,
                "connected": bus_health.connected,
                "detail": bus_health.detail,
                "topics": bus_health.topics,
            },
            "store": c.store.health(),
            "pipeline": {
                **stats,
                "symbols_tracked": len(snap["symbols"]),
            },
            "alerts": {
                "queue_depth": len(c.alert_queue),
                "dropped_total": c.alert_queue.dropped_total,
                "raised_total": stats["alerts_raised"],
            },
            "llm": {
                "provider": c.settings.llm_provider.value,
                # offline is a mock; the dashboard shows a banner for it.
                "is_mock": c.settings.llm_provider.value == "offline",
                "active_provider": llm_stats.active_provider if llm_stats else None,
                "fallbacks_total": llm_stats.fallbacks_total if llm_stats else 0,
                "last_fallback_reason": llm_stats.last_fallback_reason if llm_stats else None,
                "cache_hit_rate": llm_stats.cache_hit_rate if llm_stats else None,
                "p95_latency_ms": llm_stats.p95_latency_ms if llm_stats else None,
            },
            "components": components,
        }

    @app.get("/health/pipeline")
    def health_pipeline() -> dict:
        c = ctx()
        bus_health = c.bus.health()
        if not bus_health.connected:
            raise HTTPException(
                status_code=503,
                detail={
                    "reason": "bus_disconnected",
                    "message": (
                        f"the {bus_health.adapter.value} event bus is not reachable; "
                        f"pipeline state may be stale"
                    ),
                },
            )
        stats = c.runner.snapshot()["stats"]
        return {
            "bus_connected": True,
            "bus_adapter": bus_health.adapter.value,
            "data_source": "replay",
            "ingest_rate": stats["ingest_rate"],
            "watermark_lag_ms": stats["watermark_lag_ms"],
            "late_events_total": stats["late_events_total"],
            "dropped_events_total": stats["dropped_events_total"],
            "stage_latency_ms": stats["stage_latency_ms"],
            "residuals_emitted": stats["residuals_emitted"],
            "alert_queue_depth": len(c.alert_queue),
        }

    # ------------------------------------------------------------------ #
    # Universe / leaderboard
    # ------------------------------------------------------------------ #

    @app.get("/universe")
    def universe() -> dict:
        c = ctx()
        # read_fresh, not find: the selector runs as its own process, and a
        # long-lived montydb client does not see another process's writes.
        rows = c.store.read_fresh(UNIVERSES, limit=1, sort=[("as_of", -1)])
        latest = rows[0] if rows else None
        if latest is None:
            raise HTTPException(
                status_code=404,
                detail=(
                    "no universe has been built yet. Run: "
                    "python -m services.selector.run"
                ),
            )
        return latest

    @app.get("/leaderboard")
    def leaderboard(basis: str = Query("trend", pattern="^(trend|short)$")) -> list[dict]:
        """Ranked view of the tracked symbols.

        ``basis`` exposes the two-level strategy: membership is fixed by the
        pre-market selector, and this only changes the *ranking* within it.
        """
        c = ctx()
        snap = c.runner.snapshot()
        rows = []

        universe_rows = c.store.read_fresh(UNIVERSES, limit=1, sort=[("as_of", -1)])
        scores = universe_rows[0].get("scores", {}) if universe_rows else {}

        for symbol, s in snap["symbols"].items():
            feats = (s.get("last_features") or {}).get("features", {})
            last = (s.get("last_features") or {}).get("price")
            sel = scores.get(symbol, {})

            history = c.snapshot_features(symbol, 2)
            change_pct = None
            if len(history) == 2 and history[0]["price"]:
                change_pct = (history[1]["price"] / history[0]["price"] - 1.0) * 100.0

            resid = c.snapshot_residuals(symbol, 1)
            drift_state = "clear"
            with c._lock:
                if any(a.symbol == symbol for a in list(c.recent_alerts)[:20]):
                    drift_state = "alert"
                elif s.get("detector_ready"):
                    drift_state = "watch" if (feats.get("realised_vol") or 0) > 0.004 else "clear"

            rows.append(
                {
                    "symbol": symbol,
                    "last": last,
                    "change_pct": change_pct,
                    "trend_score": sel.get("trend_score"),
                    "momentum_score": feats.get("macd_hist"),
                    "composite_score": sel.get("composite"),
                    "rsi": feats.get("rsi"),
                    "macd_hist": feats.get("macd_hist"),
                    "bb_pct": feats.get("bb_pct"),
                    "realised_vol": feats.get("realised_vol"),
                    "atr": feats.get("atr"),
                    "residual": resid[0]["residual"] if resid else None,
                    "drift_state": drift_state,
                    "ticks": s["ticks"],
                    "residuals": s["residuals"],
                    "model_warm": s["model_warm"],
                    "detector_ready": s["detector_ready"],
                    "detector_progress": s["detector_progress"],
                    "as_of": (s.get("last_features") or {}).get("process_ts"),
                }
            )

        key = "trend_score" if basis == "trend" else "momentum_score"
        rows.sort(key=lambda r: (r.get(key) is None, -(r.get(key) or 0)))
        return rows

    # ------------------------------------------------------------------ #
    # Per-symbol
    # ------------------------------------------------------------------ #

    @app.get("/symbols/{symbol}/features")
    def features(symbol: str, limit: int = Query(200, ge=1, le=FEATURE_RING)) -> list[dict]:
        return ctx().snapshot_features(symbol.upper(), limit)

    @app.get("/symbols/{symbol}/residuals")
    def residuals(symbol: str, limit: int = Query(300, ge=1, le=RESIDUAL_RING)) -> list[dict]:
        return ctx().snapshot_residuals(symbol.upper(), limit)

    @app.get("/stream/residuals")
    def residual_stream(limit: int = Query(300, ge=1, le=RESIDUAL_RING)) -> list[dict]:
        return ctx().snapshot_residuals(None, limit)

    # ------------------------------------------------------------------ #
    # Alerts
    # ------------------------------------------------------------------ #

    @app.get("/alerts")
    def alerts(
        symbol: str | None = None,
        severity: Severity | None = None,
        limit: int = Query(50, ge=1, le=200),
    ) -> list[dict]:
        c = ctx()
        with c._lock:
            items = list(c.recent_alerts)
        if symbol:
            items = [a for a in items if a.symbol == symbol.upper()]
        if severity:
            items = [a for a in items if a.severity >= severity]
        return [json.loads(a.model_dump_json()) for a in items[:limit]]

    @app.get("/alerts/stream")
    async def alerts_stream() -> StreamingResponse:
        c = ctx()

        async def gen():
            q = c.subscribe_alerts()
            try:
                # Replay what is already known so a late-joining dashboard is
                # not blank until the next alert happens to fire.
                with c._lock:
                    backlog = list(c.recent_alerts)[:20]
                for a in reversed(backlog):
                    yield f"event: drift\ndata: {a.model_dump_json()}\n\n".encode()
                while True:
                    try:
                        alert = await asyncio.wait_for(q.get(), timeout=15.0)
                        yield f"event: drift\ndata: {alert.model_dump_json()}\n\n".encode()
                    except asyncio.TimeoutError:
                        yield b": keepalive\n\n"
            finally:
                c.unsubscribe_alerts(q)

        return StreamingResponse(
            gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/alerts/{alert_id}/explain")
    def explain(alert_id: str) -> dict:
        """Run the interpretability path for one alert."""
        c = ctx()
        with c._lock:
            match = next((a for a in c.recent_alerts if a.alert_id == alert_id), None)
        if match is None:
            raise HTTPException(status_code=404, detail=f"unknown alert {alert_id}")

        from services.agents.justify import DocumentRetriever, justify_alert

        explained = justify_alert(match, DocumentRetriever(c.store), c.llm)
        with c._lock:
            for i, a in enumerate(c.recent_alerts):
                if a.alert_id == alert_id:
                    c.recent_alerts[i] = explained
                    break
        return json.loads(explained.model_dump_json())

    # ------------------------------------------------------------------ #
    # Analysis + reports
    # ------------------------------------------------------------------ #

    @app.post("/analysis/run")
    def analysis_run(symbol: str = Query(...)) -> dict:
        from services.agents.orchestrator import run_analysis

        c = ctx()
        result = run_analysis(symbol.upper(), c, c.llm)
        c.analysis_runs[result["run_id"]] = result
        return result

    @app.get("/analysis/{run_id}")
    def analysis_get(run_id: str) -> dict:
        run = ctx().analysis_runs.get(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail=f"unknown run {run_id}")
        return run

    @app.get("/reports/{name}")
    def report(name: str) -> FileResponse:
        path = (ctx().settings.out_dir / name).resolve()
        out_dir = ctx().settings.out_dir.resolve()
        # Contain the path: a report name must not escape the output directory.
        if out_dir not in path.parents or not path.exists():
            raise HTTPException(status_code=404, detail=f"no report named {name}")
        return FileResponse(path, media_type="application/pdf", filename=path.name)

    # ------------------------------------------------------------------ #
    # Metrics
    # ------------------------------------------------------------------ #

    @app.get("/metrics", response_class=PlainTextResponse)
    def metrics() -> str:
        c = ctx()
        snap = c.runner.snapshot()
        s = snap["stats"]
        llm = c._llm_router.stats if c._llm_router else None

        lines = [
            "# HELP pipeline_events_ingested_total Events consumed from the bus.",
            "# TYPE pipeline_events_ingested_total counter",
            f"pipeline_events_ingested_total {s['events_processed']}",
            "# HELP pipeline_late_events_total Events behind the watermark but processed.",
            "# TYPE pipeline_late_events_total counter",
            f"pipeline_late_events_total {s['late_events_total']}",
            "# HELP pipeline_dropped_events_total Events discarded beyond allowed lateness.",
            "# TYPE pipeline_dropped_events_total counter",
            f"pipeline_dropped_events_total {s['dropped_events_total']}",
            "# HELP hat_residuals_total Residuals emitted.",
            "# TYPE hat_residuals_total counter",
            f"hat_residuals_total {s['residuals_emitted']}",
            "# HELP drift_events_total Drift alerts raised.",
            "# TYPE drift_events_total counter",
            f"drift_events_total {s['alerts_raised']}",
            "# HELP alert_queue_depth Alerts awaiting consumption.",
            "# TYPE alert_queue_depth gauge",
            f"alert_queue_depth {len(c.alert_queue)}",
            "# HELP alert_queue_dropped_total Alerts lost to queue saturation.",
            "# TYPE alert_queue_dropped_total counter",
            f"alert_queue_dropped_total {c.alert_queue.dropped_total}",
        ]
        if s["stage_latency_ms"] is not None:
            lines += [
                "# HELP pipeline_stage_latency_ms Last observed process_ts - ingest_ts.",
                "# TYPE pipeline_stage_latency_ms gauge",
                f"pipeline_stage_latency_ms {s['stage_latency_ms']:.3f}",
            ]
        if llm:
            lines += [
                "# HELP llm_fallback_total Times the router failed over.",
                "# TYPE llm_fallback_total counter",
                f"llm_fallback_total {llm.fallbacks_total}",
                "# HELP llm_cache_hits_total Reasoning-cache hits.",
                "# TYPE llm_cache_hits_total counter",
                f"llm_cache_hits_total {llm.cache_hits}",
            ]
        for symbol, d in snap["symbols"].items():
            lines.append(f'pipeline_symbol_ticks_total{{symbol="{symbol}"}} {d["ticks"]}')
            lines.append(f'hat_samples_seen{{symbol="{symbol}"}} {d["model_samples"]}')
        return "\n".join(lines) + "\n"

    return app
