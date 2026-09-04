"""The stream processor: bus -> features -> HAT -> residuals -> drift -> alerts.

A native incremental stage graph. Each stage is a stateful per-symbol operator
updated once per event in O(1); there is no batch recompute and no re-scan, so
the whole graph inherits the constant-time property the indicator benchmark
established.

**Watermarks and lateness.** The processor tracks the maximum ``event_ts`` seen
per symbol. ``allowed_lateness_s`` is measured in **event time**, so it must be
sized against the bar interval, not against wall clock. An arriving event
older than ``watermark - allowed_lateness`` is
counted in ``dropped_events_total`` and skipped, because folding it into
stateful operators built on ordered arrival would silently corrupt them. An
event that is merely out of order but inside the budget is counted in
``late_events_total`` and processed normally. The two counters are distinct on
purpose: late events are handled, dropped events are lost, and a dashboard that
conflated them could not tell a healthy stream from a lossy one.

**Ordering.** Per-symbol ordering is what every operator here depends on, and
the bus guarantees it within a partition with symbol as the key. Cross-symbol
ordering is neither guaranteed nor needed — each symbol owns its own operators.

**Offsets.** Committed only after a batch is fully processed, which makes
delivery at-least-once. Duplicates from a replayed batch are dropped by
``event_id``, so reprocessing is safe.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable

from packages.schemas.alerts import DriftAlert
from packages.schemas.events import MarketTick
from packages.schemas.provenance import utcnow
from services.ml.alerts.queue import GlobalAlertQueue
from services.ml.drift.sliding_window_detector import (
    DetectorConfig,
    SlidingWindowDetector,
)
from services.ml.hat import HATPredictor, Residual
from services.pipeline.indicators.bollinger import BollingerBands
from services.pipeline.indicators.heikin_ashi import HeikinAshi
from services.pipeline.indicators.macd import MACD
from services.pipeline.indicators.rsi import RSI
from services.pipeline.indicators.vol import Volatility
from services.ports.event_bus import Consumer, EventBus, Record

_LOG = logging.getLogger("pipeline")

DEFAULT_TOPIC = "market.ticks"
DEFAULT_GROUP = "pipeline"
# EVENT-TIME lateness budget, in seconds -- not wall-clock arrival delay.
# These are different quantities that were briefly conflated: the pacer's
# identically-named knob measures how long an event is held back before
# publishing, while this one measures how far behind the watermark an event's
# own event_ts sits. With 5-minute bars, reordering an event by a single
# position puts it 300s behind in event time, so a 30s budget dropped 6% of a
# perfectly healthy replay. Sized here at three bars of a 5-minute series.
DEFAULT_ALLOWED_LATENESS_S = 900.0
# Bounded dedup memory. Large enough to absorb a redelivered batch, small
# enough not to grow without limit on a long run.
DEDUP_CAPACITY = 50_000


@dataclass(slots=True)
class FeatureVector:
    """Everything computed for one tick. None means not yet warm, never zero."""

    symbol: str
    event_ts: datetime
    ingest_ts: datetime
    process_ts: datetime
    close: float
    volume: float

    rsi: float | None = None
    macd: float | None = None
    macd_signal: float | None = None
    macd_hist: float | None = None
    bb_upper: float | None = None
    bb_middle: float | None = None
    bb_lower: float | None = None
    bb_pct: float | None = None
    ha_open: float | None = None
    ha_high: float | None = None
    ha_low: float | None = None
    ha_close: float | None = None
    realised_vol: float | None = None
    ewma_vol: float | None = None
    atr: float | None = None

    @property
    def process_lag_ms(self) -> float:
        """Real end-to-end stage latency for this event."""
        return (self.process_ts - self.ingest_ts).total_seconds() * 1000.0

    def model_inputs(self) -> dict[str, float]:
        """Warm features only — the HAT must never see a placeholder."""
        candidates = {
            "rsi": self.rsi,
            "macd": self.macd,
            "macd_hist": self.macd_hist,
            "bb_pct": self.bb_pct,
            "realised_vol": self.realised_vol,
            "ewma_vol": self.ewma_vol,
            "atr": self.atr,
        }
        return {k: v for k, v in candidates.items() if v is not None}

    def to_dict(self) -> dict:
        return {
            "type": "tick",
            "symbol": self.symbol,
            "event_ts": self.event_ts.isoformat(),
            "ingest_ts": self.ingest_ts.isoformat(),
            "process_ts": self.process_ts.isoformat(),
            "price": self.close,
            "volume": self.volume,
            "process_lag_ms": self.process_lag_ms,
            "features": {
                "rsi": self.rsi,
                "macd": self.macd,
                "macd_signal": self.macd_signal,
                "macd_hist": self.macd_hist,
                "bb_upper": self.bb_upper,
                "bb_lower": self.bb_lower,
                "bb_pct": self.bb_pct,
                "ha_open": self.ha_open,
                "ha_high": self.ha_high,
                "ha_low": self.ha_low,
                "ha_close": self.ha_close,
                "realised_vol": self.realised_vol,
                "ewma_vol": self.ewma_vol,
                "atr": self.atr,
            },
        }


class SymbolState:
    """All per-symbol operators. One instance per symbol, single-threaded."""

    __slots__ = (
        "symbol", "rsi", "macd", "bollinger", "heikin", "vol",
        "model", "detector", "watermark", "ticks", "last_features",
        "last_residual", "residual_count",
    )

    def __init__(self, symbol: str, *, detector_config: DetectorConfig, horizon: int,
                 min_samples: int) -> None:
        self.symbol = symbol
        self.rsi = RSI(14)
        self.macd = MACD()
        self.bollinger = BollingerBands(20, 2.0)
        self.heikin = HeikinAshi()
        self.vol = Volatility(20)
        self.model = HATPredictor(symbol, horizon=horizon, min_samples=min_samples)
        self.detector = SlidingWindowDetector(symbol, detector_config)
        self.watermark: datetime | None = None
        self.ticks = 0
        self.last_features: FeatureVector | None = None
        self.last_residual: Residual | None = None
        self.residual_count = 0


@dataclass(slots=True)
class PipelineStats:
    """Counters surfaced on /health and /metrics."""

    events_ingested: int = 0
    events_processed: int = 0
    duplicates_dropped: int = 0
    late_events_total: int = 0
    dropped_events_total: int = 0
    residuals_emitted: int = 0
    alerts_raised: int = 0
    malformed_events: int = 0
    started_at: float = field(default_factory=time.monotonic)
    last_event_at: datetime | None = None
    watermark_lag_ms: float | None = None
    stage_latency_ms: float | None = None

    @property
    def uptime_s(self) -> float:
        return time.monotonic() - self.started_at

    @property
    def ingest_rate(self) -> float | None:
        return self.events_processed / self.uptime_s if self.uptime_s > 0 else None


class PipelineRunner:
    """Consumes the bus and drives the full incremental graph."""

    def __init__(
        self,
        bus: EventBus,
        *,
        topic: str = DEFAULT_TOPIC,
        group: str = DEFAULT_GROUP,
        alert_queue: GlobalAlertQueue | None = None,
        detector_config: DetectorConfig | None = None,
        horizon: int = 1,
        min_samples: int = 60,
        allowed_lateness_s: float = DEFAULT_ALLOWED_LATENESS_S,
        on_feature: Callable[[FeatureVector], None] | None = None,
        on_residual: Callable[[Residual], None] | None = None,
        on_alert: Callable[[DriftAlert], None] | None = None,
        from_beginning: bool = True,
    ) -> None:
        self._bus = bus
        self._topic = topic
        self._group = group
        self._alerts = alert_queue or GlobalAlertQueue()
        self._detector_config = detector_config or DetectorConfig()
        self._horizon = horizon
        self._min_samples = min_samples
        self._allowed_lateness = timedelta(seconds=allowed_lateness_s)
        self._on_feature = on_feature
        self._on_residual = on_residual
        self._on_alert = on_alert
        self._from_beginning = from_beginning

        self._symbols: dict[str, SymbolState] = {}
        self._seen_ids: OrderedDict[str, None] = OrderedDict()
        self.stats = PipelineStats()
        self._consumer: Consumer | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ #

    @property
    def alert_queue(self) -> GlobalAlertQueue:
        return self._alerts

    def symbols(self) -> list[str]:
        with self._lock:
            return sorted(self._symbols)

    def state_for(self, symbol: str) -> SymbolState | None:
        with self._lock:
            return self._symbols.get(symbol)

    def snapshot(self) -> dict:
        """Everything the API needs, taken under one lock."""
        with self._lock:
            return {
                "symbols": {
                    s: {
                        "ticks": st.ticks,
                        "residuals": st.residual_count,
                        "detector_ready": st.detector.is_ready,
                        "detector_progress": st.detector.progress_message(),
                        "model_samples": st.model.n_samples_seen,
                        "model_warm": st.model.is_warm,
                        "last_features": (
                            st.last_features.to_dict() if st.last_features else None
                        ),
                    }
                    for s, st in self._symbols.items()
                },
                "stats": {
                    "events_processed": self.stats.events_processed,
                    "duplicates_dropped": self.stats.duplicates_dropped,
                    "late_events_total": self.stats.late_events_total,
                    "dropped_events_total": self.stats.dropped_events_total,
                    "residuals_emitted": self.stats.residuals_emitted,
                    "alerts_raised": self.stats.alerts_raised,
                    "malformed_events": self.stats.malformed_events,
                    "ingest_rate": self.stats.ingest_rate,
                    "watermark_lag_ms": self.stats.watermark_lag_ms,
                    "stage_latency_ms": self.stats.stage_latency_ms,
                },
            }

    # ------------------------------------------------------------------ #

    def _is_duplicate(self, event_id: str) -> bool:
        """Bounded dedup, so at-least-once redelivery is idempotent."""
        if event_id in self._seen_ids:
            return True
        self._seen_ids[event_id] = None
        if len(self._seen_ids) > DEDUP_CAPACITY:
            self._seen_ids.popitem(last=False)
        return False

    def process_record(self, record: Record) -> FeatureVector | None:
        """Handle one bus record end to end. Returns the features, if produced."""
        self.stats.events_ingested += 1

        try:
            tick = MarketTick.model_validate_json(record.value)
        except Exception as exc:  # noqa: BLE001
            # A malformed event is counted and skipped, never allowed to kill
            # the consumer loop — one bad record must not stop the stream.
            self.stats.malformed_events += 1
            _LOG.warning(
                "malformed event at %s/%d offset %d: %s",
                record.topic, record.partition, record.offset, exc,
            )
            return None

        if self._is_duplicate(tick.event_id):
            self.stats.duplicates_dropped += 1
            return None

        with self._lock:
            state = self._symbols.get(tick.symbol)
            if state is None:
                state = SymbolState(
                    tick.symbol,
                    detector_config=self._detector_config,
                    horizon=self._horizon,
                    min_samples=self._min_samples,
                )
                self._symbols[tick.symbol] = state
                _LOG.info("tracking new symbol: %s", tick.symbol)

        # --- watermark and lateness -----------------------------------
        if state.watermark is None or tick.event_ts > state.watermark:
            state.watermark = tick.event_ts
        else:
            behind = state.watermark - tick.event_ts
            if behind > self._allowed_lateness:
                # Beyond the budget. Folding this into ordered stateful
                # operators would corrupt them, so it is dropped and counted.
                self.stats.dropped_events_total += 1
                _LOG.debug(
                    "dropping %s event %ss behind watermark",
                    tick.symbol, behind.total_seconds(),
                )
                return None
            self.stats.late_events_total += 1

        # Lag of this event behind its symbol's watermark. Deliberately not
        # (now - watermark): on a historical replay that measures how old the
        # source data is, which is a large meaningless number, not a health
        # signal about the pipeline.
        self.stats.watermark_lag_ms = max(
            (state.watermark - tick.event_ts).total_seconds() * 1000.0, 0.0
        )

        features = self._compute_features(state, tick)
        state.ticks += 1
        state.last_features = features
        self.stats.events_processed += 1
        self.stats.last_event_at = tick.event_ts
        self.stats.stage_latency_ms = features.process_lag_ms

        if self._on_feature:
            self._on_feature(features)

        self._run_model_and_drift(state, tick, features)
        return features

    def _compute_features(self, state: SymbolState, tick: MarketTick) -> FeatureVector:
        bar = dict(
            open=tick.open, high=tick.high, low=tick.low, close=tick.close
        )
        rsi = state.rsi.update(**bar)
        macd = state.macd.update(**bar)
        bb = state.bollinger.update(**bar)
        ha = state.heikin.update(**bar)
        vol = state.vol.update(**bar)

        return FeatureVector(
            symbol=tick.symbol,
            event_ts=tick.event_ts,
            ingest_ts=tick.ingest_ts,
            process_ts=utcnow(),
            close=tick.close,
            volume=tick.volume,
            rsi=rsi,
            macd=macd.macd if macd else None,
            macd_signal=macd.signal if macd else None,
            macd_hist=macd.histogram if macd else None,
            bb_upper=bb.upper if bb else None,
            bb_middle=bb.middle if bb else None,
            bb_lower=bb.lower if bb else None,
            bb_pct=bb.percent_b if bb else None,
            ha_open=ha.ha_open if ha else None,
            ha_high=ha.ha_high if ha else None,
            ha_low=ha.ha_low if ha else None,
            ha_close=ha.ha_close if ha else None,
            realised_vol=vol.realised if vol else None,
            ewma_vol=vol.ewma if vol else None,
            atr=vol.atr if vol else None,
        )

    def _run_model_and_drift(
        self, state: SymbolState, tick: MarketTick, features: FeatureVector
    ) -> None:
        inputs = features.model_inputs()
        if not inputs:
            return  # indicators still warming; nothing to predict from

        _, residual = state.model.observe(
            event_ts=tick.event_ts, close=tick.close, features=inputs
        )
        if residual is None:
            return

        state.last_residual = residual
        state.residual_count += 1
        self.stats.residuals_emitted += 1
        if self._on_residual:
            self._on_residual(residual)

        outcome = state.detector.update(
            residual.residual,
            event_ts=tick.event_ts,
            model_version=residual.model_version,
        )
        if outcome.alert is not None:
            self._alerts.push(outcome.alert)
            self.stats.alerts_raised += 1
            _LOG.info(
                "ALERT %s severity=%s kl=%.4f ks=%.3f p=%.2e",
                outcome.alert.symbol,
                outcome.alert.severity.value,
                outcome.alert.kl,
                outcome.alert.ks_stat,
                outcome.alert.p_value,
            )
            if self._on_alert:
                self._on_alert(outcome.alert)

    # ------------------------------------------------------------------ #

    def run_once(self, max_records: int = 500) -> int:
        """Process one batch. Returns how many records were consumed."""
        if self._consumer is None:
            self._consumer = self._bus.subscribe(
                self._topic, group=self._group, from_beginning=self._from_beginning
            )

        batch = self._consumer.poll(max_records=max_records, timeout_s=0.2)
        if not batch:
            return 0

        for record in batch:
            self.process_record(record)

        # Commit only after the whole batch is processed: a crash mid-batch
        # replays it, which is at-least-once and safe because of dedup.
        self._consumer.commit()
        return len(batch)

    def run_forever(self, *, idle_sleep_s: float = 0.2) -> None:
        _LOG.info(
            "pipeline starting: topic=%s group=%s adapter=%s",
            self._topic, self._group, self._bus.adapter.value,
        )
        while not self._stop.is_set():
            if self.run_once() == 0:
                time.sleep(idle_sleep_s)
        _LOG.info("pipeline stopped after %d event(s)", self.stats.events_processed)

    def stop(self) -> None:
        self._stop.set()

    def close(self) -> None:
        self.stop()
        if self._consumer is not None:
            self._consumer.close()
