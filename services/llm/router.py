"""LLM port with provider failover, a reasoning cache, and an offline mode.

Providers, selected by ``LLM_PROVIDER``:

* ``groq`` — free tier, serves Qwen. Fast; the easiest way to get real
  generation into the demo.
* ``openrouter`` — free tier, serves Qwen and others via ``:free`` model ids.
* ``gemini`` — free tier, via Google's OpenAI-compatible endpoint.
* ``openai`` — paid.
* ``offline`` — **a mock**. Produces deterministic extractive text from the
  retrieved context so the pipeline is demoable with no API keys. It logs a
  loud warning, is listed in ``docs/MOCKS.md``, and the dashboard shows a
  banner. It never claims to be a model.

**Failover spans every configured provider**, not a single hardcoded pair.
Whichever provider ``LLM_PROVIDER`` names is primary; every other provider with
a key becomes a fallback, cheapest first. That matters most on free tiers,
where a 429 is routine rather than exceptional.

**Failover is visible, not silent.** Every fallback increments a counter and is
surfaced on ``/health`` and in the dashboard header. A system quietly running
on its backup provider looks identical to a healthy one, which is precisely the
failure mode the "no silent fallbacks" rule exists to prevent.

**The reasoning cache** keys on (provider, prompt), so a repeated demo is fast
and cheap — and on a free tier, less likely to hit a rate limit. Hits and
misses are counted, because "caching reduces redundant calls" is only a claim
until a hit rate is shown.
"""

from __future__ import annotations

import hashlib
import logging
import time
from dataclasses import dataclass, field
from typing import Protocol

_LOG = logging.getLogger("llm")

OFFLINE_WARNING = (
    "WARNING: LLM running in mock mode (LLM_PROVIDER=offline). Generated text "
    "is extractive, assembled from retrieved documents by rule -- no model is "
    "being called. Set GROQ_API_KEY (free: https://console.groq.com/keys) and "
    "LLM_PROVIDER=groq for real generation."
)


@dataclass(slots=True)
class LLMResponse:
    text: str
    provider: str
    model: str
    latency_ms: float
    cached: bool = False
    fell_back_from: str | None = None


@dataclass(slots=True)
class LLMStats:
    """Counters exported on /health and /metrics."""

    requests_total: int = 0
    cache_hits: int = 0
    cache_misses: int = 0
    fallbacks_total: int = 0
    failures_total: int = 0
    latencies_ms: list[float] = field(default_factory=list)
    active_provider: str = "offline"
    last_fallback_reason: str | None = None

    @property
    def cache_hit_rate(self) -> float | None:
        total = self.cache_hits + self.cache_misses
        return self.cache_hits / total if total else None

    @property
    def p95_latency_ms(self) -> float | None:
        """None, not zero, when nothing has been measured yet."""
        if not self.latencies_ms:
            return None
        ordered = sorted(self.latencies_ms)
        return ordered[min(int(len(ordered) * 0.95), len(ordered) - 1)]


class Provider(Protocol):
    name: str
    model: str

    def generate(self, prompt: str, *, max_tokens: int) -> str: ...


class OfflineProvider:
    """Deterministic extractive generation. A mock, and says so."""

    name = "offline"
    model = "extractive-v1"

    def __init__(self) -> None:
        _LOG.warning(OFFLINE_WARNING)

    def generate(self, prompt: str, *, max_tokens: int = 512) -> str:
        # Pull the context block the caller supplied and summarise it by rule.
        # No invention: every sentence emitted is drawn from the input.
        marker = "CONTEXT:"
        context = prompt.split(marker, 1)[1] if marker in prompt else prompt
        lines = [ln.strip(" -\t") for ln in context.splitlines() if ln.strip()]
        salient = [ln for ln in lines if len(ln) > 40][:4]
        if not salient:
            salient = lines[:3]

        body = " ".join(salient)
        if len(body) > max_tokens * 4:
            body = body[: max_tokens * 4].rsplit(" ", 1)[0] + "…"
        return (
            "[offline mode — extractive summary, no model was called] " + body
            if body
            else "[offline mode — no context was retrieved to summarise]"
        )


class LLMRouter:
    """Chooses a provider, fails over visibly, and caches reasoning."""

    def __init__(
        self,
        primary: Provider,
        fallbacks: list[Provider] | None = None,
        *,
        cache_enabled: bool = True,
    ) -> None:
        self._primary = primary
        self._fallbacks = list(fallbacks or [])
        self._cache: dict[str, str] = {}
        self._cache_enabled = cache_enabled
        self.stats = LLMStats(active_provider=primary.name)

    @property
    def chain(self) -> list[str]:
        """Provider names in the order they will be tried."""
        return [self._primary.name] + [f.name for f in self._fallbacks]

    @property
    def is_offline(self) -> bool:
        return self._primary.name == "offline"

    @classmethod
    def from_settings(cls, settings) -> "LLMRouter":
        """Build the router from config. The single selection point."""
        from services.llm.providers import (
            SPECS,
            OpenAICompatibleProvider,
            available_providers,
        )

        choice = settings.llm_provider.value
        if choice == "offline":
            return cls(OfflineProvider())

        keys = {
            "groq": settings.groq_api_key,
            "openrouter": settings.openrouter_api_key,
            "gemini": settings.gemini_api_key,
            "openai": settings.openai_api_key,
        }
        models = {
            "groq": settings.groq_model,
            "openrouter": settings.openrouter_model,
            "gemini": settings.gemini_model,
            "openai": settings.openai_model,
        }

        if not keys.get(choice):
            spec = SPECS[choice]
            raise ValueError(
                f"LLM_PROVIDER={choice} but {spec.env_key} is not set. "
                f"Get a free key at {spec.docs}, or use LLM_PROVIDER=offline."
            )

        primary = OpenAICompatibleProvider(SPECS[choice], keys[choice], models.get(choice))

        # Every other provider with a key becomes a fallback, cheapest first.
        fallbacks = [
            OpenAICompatibleProvider(SPECS[name], keys[name], models.get(name))
            for name in available_providers(settings)
            if name != choice
        ]
        if not fallbacks:
            _LOG.warning(
                "%s selected with no other provider key configured: there is no "
                "failover target, so a 429 surfaces as an error rather than a "
                "degraded response. Free tiers rate-limit readily -- consider "
                "setting a second key.",
                choice,
            )
        else:
            _LOG.info("LLM chain: %s", " -> ".join([choice] + [f.name for f in fallbacks]))

        return cls(primary, fallbacks)

    @staticmethod
    def _key(provider: str, prompt: str) -> str:
        return hashlib.blake2b(
            f"{provider}|{prompt}".encode("utf-8"), digest_size=16
        ).hexdigest()

    def generate(self, prompt: str, *, max_tokens: int = 512) -> LLMResponse:
        self.stats.requests_total += 1
        key = self._key(self._primary.name, prompt)

        if self._cache_enabled and key in self._cache:
            self.stats.cache_hits += 1
            return LLMResponse(
                text=self._cache[key],
                provider=self._primary.name,
                model=self._primary.model,
                latency_ms=0.0,
                cached=True,
            )
        self.stats.cache_misses += 1

        started = time.perf_counter()
        errors: list[str] = []

        for index, provider in enumerate([self._primary, *self._fallbacks]):
            try:
                text = provider.generate(prompt, max_tokens=max_tokens)
            except Exception as exc:  # noqa: BLE001
                self.stats.failures_total += 1
                errors.append(f"{provider.name}: {exc}")
                _LOG.warning("provider %s failed: %s", provider.name, exc)
                continue

            latency = (time.perf_counter() - started) * 1000.0
            self.stats.latencies_ms.append(latency)
            if self._cache_enabled:
                self._cache[key] = text
            self.stats.active_provider = provider.name

            if index > 0:
                # Failover is never silent: counted, logged, and shown on
                # /health and in the dashboard banner.
                self.stats.fallbacks_total += 1
                self.stats.last_fallback_reason = errors[0][:200]
                _LOG.warning(
                    "FAILED OVER to %s after %d failure(s). Surfaced on /health "
                    "and in the dashboard header.",
                    provider.name,
                    index,
                )

            return LLMResponse(
                text=text,
                provider=provider.name,
                model=provider.model,
                latency_ms=latency,
                fell_back_from=self._primary.name if index > 0 else None,
            )

        # Every provider failed. Raise rather than returning something
        # plausible: a silent empty narrative in an investment report is worse
        # than an error the operator can see.
        raise RuntimeError("all LLM providers failed: " + "; ".join(errors))
