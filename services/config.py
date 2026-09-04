"""Runtime configuration and adapter selection.

Adapter choice happens **here, once, at startup** — never with an inline
``try: import kafka except ImportError`` at a call site. That pattern is what
turns one missing runtime into eight blocked subsystems, and it hides which
implementation is actually live.

``RUNTIME_PROFILE`` sets the defaults; each port can be overridden
individually, so a hybrid (local bus, real mongod) is one env var away.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def load_dotenv(path: Path | None = None, *, override: bool = False) -> int:
    """Load KEY=VALUE pairs from .env into the environment.

    Hand-rolled rather than pulling in python-dotenv: the format needed here is
    a handful of lines, and every dependency in the local profile has to earn
    its place. Real environment variables win by default, so
    `LLM_PROVIDER=groq make demo` still overrides the file.
    """
    path = path or REPO_ROOT / ".env"
    if not path.exists():
        return 0

    loaded = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()

        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            # Quoted: take it verbatim. A '#' inside a quoted secret is part of
            # the secret, so comment-stripping must not run here.
            value = value[1:-1]
        else:
            # Unquoted: strip a trailing inline comment. The shipped
            # .env.example annotates values this way
            # (`EVENT_BUS=local  # local | kafka`), and without this the
            # comment becomes part of the value and every enum lookup fails.
            value = value.split("#", 1)[0].strip()

        if not value:
            continue
        if override or key not in os.environ:
            os.environ[key] = value
            loaded += 1
    return loaded


class Profile(StrEnum):
    LOCAL = "local"
    COMPOSE = "compose"


class BusChoice(StrEnum):
    LOCAL = "local"
    KAFKA = "kafka"


class DocumentDBChoice(StrEnum):
    MONTY = "monty"
    MONGO = "mongo"


class MarketSourceChoice(StrEnum):
    """Where ticks come from. yahoo_ws needs no key and is the live default."""

    REPLAY = "replay"
    YAHOO_WS = "yahoo_ws"
    FINNHUB_WS = "finnhub_ws"
    ALPACA_WS = "alpaca_ws"



class LLMChoice(StrEnum):
    """Free tiers first: groq and openrouter both serve Qwen at no cost."""

    OFFLINE = "offline"
    GROQ = "groq"
    OPENROUTER = "openrouter"
    GEMINI = "gemini"
    OPENAI = "openai"


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default).strip()


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number, got {raw!r}") from exc


def _env_int(name: str, default: int) -> int:
    return int(_env_float(name, default))


@dataclass(frozen=True, slots=True)
class Settings:
    """Everything the runtime needs, resolved from the environment."""

    profile: Profile
    event_bus: BusChoice
    document_db: DocumentDBChoice
    llm_provider: LLMChoice

    data_dir: Path
    bus_root: Path
    store_root: Path
    out_dir: Path

    topic_ticks: str
    bus_partitions: int

    market_source: MarketSourceChoice
    # Yahoo's websocket is a ~5s snapshot feed, not a full trade tape, so a
    # short bar collapses to open==high==low==close. 30s gathers ~6 snapshots
    # and produces a bar with genuine range.
    bar_seconds: float

    api_host: str
    api_port: int
    web_port: int

    kafka_bootstrap: str
    mongo_uri: str

    # Pipeline tuning. Defaults are the values verified against the shipped
    # fixtures; see docs/RUNBOOK.md for how they were chosen.
    drift_window_size: int
    drift_cooldown_ticks: int
    hat_min_samples: int
    hat_horizon: int
    allowed_lateness_s: float

    openai_api_key: str | None = None
    gemini_api_key: str | None = None
    groq_api_key: str | None = None
    openrouter_api_key: str | None = None
    sec_user_agent: str | None = None

    # Live market-data vendors. yahoo_ws needs none of these.
    finnhub_api_key: str | None = None
    alpaca_api_key: str | None = None
    alpaca_secret_key: str | None = None

    # Model ids drift as vendors add and retire models, so each is overridable.
    # None means "use the provider's documented default".
    openai_model: str | None = None
    gemini_model: str | None = None
    groq_model: str | None = None
    openrouter_model: str | None = None

    @classmethod
    def from_env(cls) -> "Settings":
        profile = Profile(_env("RUNTIME_PROFILE", "local"))

        # Profile sets the defaults; per-port env vars override.
        bus_default = "kafka" if profile is Profile.COMPOSE else "local"
        db_default = "mongo" if profile is Profile.COMPOSE else "monty"

        return cls(
            profile=profile,
            event_bus=BusChoice(_env("EVENT_BUS", bus_default)),
            document_db=DocumentDBChoice(_env("DOCUMENT_DB", db_default)),
            llm_provider=LLMChoice(_env("LLM_PROVIDER", "offline")),
            data_dir=Path(_env("DATA_DIR", "data/replay")),
            bus_root=Path(_env("BUS_ROOT", "data/bus")),
            store_root=Path(_env("STORE_ROOT", "data/store")),
            out_dir=Path(_env("OUT_DIR", "out")),
            topic_ticks=_env("TOPIC_TICKS", "market.ticks"),
            bus_partitions=_env_int("BUS_PARTITIONS", 4),
            market_source=MarketSourceChoice(_env("MARKET_SOURCE", "replay")),
            bar_seconds=_env_float("BAR_SECONDS", 30.0),
            api_host=_env("API_HOST", "127.0.0.1"),
            api_port=_env_int("API_PORT", 8000),
            web_port=_env_int("WEB_PORT", 3000),
            kafka_bootstrap=_env("KAFKA_BOOTSTRAP", "localhost:9092"),
            mongo_uri=_env("MONGO_URI", "mongodb://localhost:27017"),
            drift_window_size=_env_int("DRIFT_WINDOW_SIZE", 80),
            drift_cooldown_ticks=_env_int("DRIFT_COOLDOWN_TICKS", 120),
            hat_min_samples=_env_int("HAT_MIN_SAMPLES", 40),
            hat_horizon=_env_int("HAT_HORIZON", 1),
            allowed_lateness_s=_env_float("ALLOWED_LATENESS_S", 900.0),
            openai_api_key=os.environ.get("OPENAI_API_KEY") or None,
            gemini_api_key=os.environ.get("GEMINI_API_KEY") or None,
            groq_api_key=os.environ.get("GROQ_API_KEY") or None,
            openrouter_api_key=os.environ.get("OPENROUTER_API_KEY") or None,
            sec_user_agent=os.environ.get("SEC_USER_AGENT") or None,
            finnhub_api_key=os.environ.get("FINNHUB_API_KEY") or None,
            alpaca_api_key=os.environ.get("ALPACA_API_KEY") or None,
            alpaca_secret_key=os.environ.get("ALPACA_SECRET_KEY") or None,
            openai_model=os.environ.get("OPENAI_MODEL") or None,
            gemini_model=os.environ.get("GEMINI_MODEL") or None,
            groq_model=os.environ.get("GROQ_MODEL") or None,
            openrouter_model=os.environ.get("OPENROUTER_MODEL") or None,
        )

    def adapter_summary(self) -> dict[str, str]:
        """What /health reports, and what the dashboard header shows."""
        return {
            "profile": self.profile.value,
            "event_bus": self.event_bus.value,
            "document_db": self.document_db.value,
            "llm_provider": self.llm_provider.value,
            "market_source": self.market_source.value,
        }

    def configured_llm_keys(self) -> list[str]:
        """Providers with a key present, cheapest first."""
        return [
            name
            for name, key in (
                ("groq", self.groq_api_key),
                ("openrouter", self.openrouter_api_key),
                ("gemini", self.gemini_api_key),
                ("openai", self.openai_api_key),
            )
            if key
        ]


_SETTINGS: Settings | None = None


def get_settings(refresh: bool = False) -> Settings:
    """Process-wide settings, resolved once. Loads .env on first call."""
    global _SETTINGS
    if _SETTINGS is None or refresh:
        load_dotenv()
        _SETTINGS = Settings.from_env()
    return _SETTINGS


def build_event_bus(settings: Settings | None = None):
    """Construct the configured EventBus. The single selection point."""
    s = settings or get_settings()
    if s.event_bus is BusChoice.LOCAL:
        from services.bus.local_log import LocalLogBus

        return LocalLogBus(s.bus_root, default_partitions=s.bus_partitions)

    from services.bus.kafka_bus import KafkaBus  # imported only when chosen

    return KafkaBus(bootstrap=s.kafka_bootstrap)


def build_document_db(settings: Settings | None = None):
    """Construct the configured DocumentDB."""
    s = settings or get_settings()
    from services.db.local_store import LocalDocumentStore

    if s.document_db is DocumentDBChoice.MONTY:
        return LocalDocumentStore(s.store_root)
    return LocalDocumentStore.mongo(s.mongo_uri)
