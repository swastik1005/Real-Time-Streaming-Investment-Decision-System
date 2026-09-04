"""Tests for provider selection, failover, and the reasoning cache.

Driven by fault-injecting fakes rather than live vendor calls: a test suite
that needs an API key is a suite that does not run in CI, and one that hits a
free tier will be rate-limited into flakiness. The fakes reproduce the
conditions that actually matter — 429, 5xx, timeout, empty content, a retired
model id — which is what the router's behaviour turns on.
"""

from __future__ import annotations

import pytest

from services.llm.providers import (
    SPECS,
    OpenAICompatibleProvider,
    ProviderError,
    available_providers,
)
from services.llm.router import LLMRouter, OfflineProvider


class FakeProvider:
    """A provider that fails a set number of times, then succeeds."""

    def __init__(self, name: str, *, fail_times: int = 0, error: Exception | None = None,
                 reply: str = "ok") -> None:
        self.name = name
        self.model = f"{name}-model"
        self.calls = 0
        self._fail_times = fail_times
        self._error = error or ProviderError(f"{name} rate limited", retryable=True, status=429)
        self._reply = reply

    def generate(self, prompt: str, *, max_tokens: int = 512) -> str:
        self.calls += 1
        if self.calls <= self._fail_times:
            raise self._error
        return f"{self._reply} from {self.name}"


class TestOfflineMock:
    def test_is_marked_as_offline(self):
        assert LLMRouter(OfflineProvider()).is_offline is True

    def test_extracts_from_context_rather_than_inventing(self):
        provider = OfflineProvider()
        text = provider.generate(
            "Summarise.\n\nCONTEXT:\n"
            "AAPL reported record services revenue for the quarter ending June.\n"
            "Analysts raised targets following the guidance update."
        )
        assert "offline mode" in text
        # Every emitted fragment must come from the input.
        assert "record services revenue" in text

    def test_says_so_when_there_is_nothing_to_summarise(self):
        assert "no context" in OfflineProvider().generate("Summarise.\n\nCONTEXT:\n")

    def test_a_real_provider_is_not_marked_offline(self):
        assert LLMRouter(FakeProvider("groq")).is_offline is False


class TestFailover:
    def test_falls_over_to_the_next_provider(self):
        primary = FakeProvider("groq", fail_times=1)
        fallback = FakeProvider("openrouter")
        router = LLMRouter(primary, [fallback])

        response = router.generate("hello")

        assert response.provider == "openrouter"
        assert response.fell_back_from == "groq"
        assert fallback.calls == 1

    def test_failover_is_counted_and_reported(self):
        router = LLMRouter(FakeProvider("groq", fail_times=1), [FakeProvider("openrouter")])
        router.generate("hello")

        assert router.stats.fallbacks_total == 1
        assert router.stats.failures_total == 1
        assert router.stats.active_provider == "openrouter"
        # The reason must be carried, not just the fact -- the dashboard banner
        # shows it, and "we failed over" without a cause is not actionable.
        assert "rate limited" in router.stats.last_fallback_reason

    def test_walks_the_whole_chain(self):
        third = FakeProvider("openai")
        router = LLMRouter(
            FakeProvider("groq", fail_times=1),
            [FakeProvider("openrouter", fail_times=1), third],
        )
        assert router.generate("hello").provider == "openai"
        assert third.calls == 1

    def test_no_failover_recorded_when_the_primary_works(self):
        router = LLMRouter(FakeProvider("groq"), [FakeProvider("openrouter")])
        response = router.generate("hello")

        assert response.provider == "groq"
        assert response.fell_back_from is None
        assert router.stats.fallbacks_total == 0

    def test_raises_when_every_provider_fails(self):
        """Never return something plausible after a total failure."""
        router = LLMRouter(
            FakeProvider("groq", fail_times=99),
            [FakeProvider("openrouter", fail_times=99)],
        )
        with pytest.raises(RuntimeError, match="all LLM providers failed"):
            router.generate("hello")

    def test_total_failure_names_every_provider(self):
        router = LLMRouter(
            FakeProvider("groq", fail_times=99), [FakeProvider("openrouter", fail_times=99)]
        )
        with pytest.raises(RuntimeError) as exc:
            router.generate("hello")
        assert "groq" in str(exc.value) and "openrouter" in str(exc.value)

    def test_single_provider_with_no_fallback_raises(self):
        router = LLMRouter(FakeProvider("groq", fail_times=99))
        with pytest.raises(RuntimeError):
            router.generate("hello")


class TestCache:
    def test_repeat_prompt_is_served_from_cache(self):
        provider = FakeProvider("groq")
        router = LLMRouter(provider)

        first = router.generate("same prompt")
        second = router.generate("same prompt")

        assert provider.calls == 1, "cache did not prevent a second vendor call"
        assert second.cached is True
        assert first.text == second.text

    def test_different_prompts_are_not_conflated(self):
        provider = FakeProvider("groq")
        router = LLMRouter(provider)
        router.generate("prompt A")
        router.generate("prompt B")
        assert provider.calls == 2

    def test_hit_rate_is_reported(self):
        router = LLMRouter(FakeProvider("groq"))
        router.generate("a")
        router.generate("a")
        router.generate("b")

        assert router.stats.cache_hits == 1
        assert router.stats.cache_misses == 2
        assert router.stats.cache_hit_rate == pytest.approx(1 / 3)

    def test_hit_rate_is_none_before_any_request(self):
        """None, not 0.0 -- an unused cache is not a 0% cache."""
        assert LLMRouter(FakeProvider("groq")).stats.cache_hit_rate is None

    def test_cache_can_be_disabled(self):
        provider = FakeProvider("groq")
        router = LLMRouter(provider, cache_enabled=False)
        router.generate("same")
        router.generate("same")
        assert provider.calls == 2


class TestStats:
    def test_p95_is_none_before_any_measurement(self):
        assert LLMRouter(FakeProvider("groq")).stats.p95_latency_ms is None

    def test_p95_is_populated_after_requests(self):
        router = LLMRouter(FakeProvider("groq"))
        for i in range(10):
            router.generate(f"prompt {i}")
        assert router.stats.p95_latency_ms is not None

    def test_request_count_includes_cache_hits(self):
        router = LLMRouter(FakeProvider("groq"))
        router.generate("a")
        router.generate("a")
        assert router.stats.requests_total == 2


class TestProviderSpecs:
    def test_free_tier_providers_are_marked(self):
        assert SPECS["groq"].free_tier is True
        assert SPECS["openrouter"].free_tier is True
        assert SPECS["openai"].free_tier is False

    def test_every_spec_points_at_a_key_page(self):
        for spec in SPECS.values():
            assert spec.docs.startswith("https://")
            assert spec.env_key.endswith("_API_KEY")

    def test_openrouter_identifies_itself(self):
        """OpenRouter deprioritises anonymous free-tier traffic."""
        headers = SPECS["openrouter"].headers("k")
        assert "HTTP-Referer" in headers and "X-Title" in headers

    def test_other_providers_send_only_auth(self):
        headers = SPECS["groq"].headers("k")
        assert set(headers) == {"Authorization", "Content-Type"}

    def test_missing_key_is_refused_with_the_signup_url(self):
        with pytest.raises(ValueError, match="console.groq.com"):
            OpenAICompatibleProvider(SPECS["groq"], "")

    def test_model_override_is_honoured(self):
        provider = OpenAICompatibleProvider(SPECS["groq"], "k", "qwen/qwen3-8b")
        assert provider.model == "qwen/qwen3-8b"
        provider.close()

    def test_default_model_is_used_when_not_overridden(self):
        provider = OpenAICompatibleProvider(SPECS["groq"], "k")
        assert provider.model == SPECS["groq"].default_model
        provider.close()


class TestProviderErrorClassification:
    """Retryable vs terminal drives whether failover is even worth attempting."""

    @pytest.mark.parametrize("retryable", [True, False])
    def test_carries_retryability(self, retryable):
        err = ProviderError("boom", retryable=retryable, status=500)
        assert err.retryable is retryable
        assert err.status == 500


class TestSettingsSelection:
    def test_available_providers_lists_only_configured_keys(self, monkeypatch):
        from services.config import get_settings

        monkeypatch.setenv("GROQ_API_KEY", "gk")
        monkeypatch.setenv("OPENROUTER_API_KEY", "ok")
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)

        settings = get_settings(refresh=True)
        assert available_providers(settings) == ["groq", "openrouter"]

    def test_offline_needs_no_key(self, monkeypatch):
        from services.config import get_settings

        for key in ("GROQ_API_KEY", "OPENROUTER_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY"):
            monkeypatch.delenv(key, raising=False)
        monkeypatch.setenv("LLM_PROVIDER", "offline")

        router = LLMRouter.from_settings(get_settings(refresh=True))
        assert router.is_offline
        assert router.chain == ["offline"]

    def test_selecting_a_provider_without_its_key_fails_with_the_signup_url(self, monkeypatch):
        from services.config import get_settings

        monkeypatch.delenv("GROQ_API_KEY", raising=False)
        monkeypatch.setenv("LLM_PROVIDER", "groq")

        with pytest.raises(ValueError, match="console.groq.com"):
            LLMRouter.from_settings(get_settings(refresh=True))

    def test_chain_puts_the_chosen_provider_first_then_the_rest(self, monkeypatch):
        from services.config import get_settings

        monkeypatch.setenv("GROQ_API_KEY", "gk")
        monkeypatch.setenv("OPENROUTER_API_KEY", "ok")
        monkeypatch.setenv("GEMINI_API_KEY", "gem")
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        monkeypatch.setenv("LLM_PROVIDER", "openrouter")

        router = LLMRouter.from_settings(get_settings(refresh=True))
        assert router.chain[0] == "openrouter"
        assert set(router.chain) == {"openrouter", "groq", "gemini"}

    def test_model_override_flows_from_env(self, monkeypatch):
        from services.config import get_settings

        monkeypatch.setenv("GROQ_API_KEY", "gk")
        monkeypatch.setenv("GROQ_MODEL", "qwen/qwen3-8b")
        monkeypatch.setenv("LLM_PROVIDER", "groq")

        router = LLMRouter.from_settings(get_settings(refresh=True))
        assert router._primary.model == "qwen/qwen3-8b"
