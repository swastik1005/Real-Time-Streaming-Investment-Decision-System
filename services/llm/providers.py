"""LLM providers, unified behind one OpenAI-compatible client.

OpenAI, Groq, OpenRouter and Gemini all expose an OpenAI-shaped
``/chat/completions`` endpoint, so they need one implementation and a base URL
rather than four SDKs. That keeps failover honest: every provider is called the
same way, so a fallback response is not subtly different in shape from a
primary one.

Uses ``httpx`` directly rather than the ``openai`` SDK — it is already a
dependency (FastAPI's test client pulls it in), and a single POST is not worth
another package that would then need pinning against four vendors.

**Free-tier providers.** Groq and OpenRouter both serve Qwen models at no cost,
which makes the demo run with real generation instead of the offline mock. Rate
limits are tight; the router's backoff and failover exist partly for that.

Model IDs drift as vendors add and retire models. Each default is overridable
with ``<PROVIDER>_MODEL``, and a 404 from the vendor is surfaced with the model
name so the fix is obvious rather than looking like an auth failure.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import httpx

_LOG = logging.getLogger("llm.providers")

REQUEST_TIMEOUT_S = 60.0


@dataclass(frozen=True, slots=True)
class ProviderSpec:
    """How to reach one vendor."""

    name: str
    base_url: str
    default_model: str
    env_key: str
    docs: str
    free_tier: bool = False

    def headers(self, api_key: str) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        if self.name == "openrouter":
            # OpenRouter asks callers to identify themselves; without these the
            # request still works but is deprioritised on the free tier.
            headers["HTTP-Referer"] = "https://github.com/team18/investment-intelligence"
            headers["X-Title"] = "Team-18 Investment Intelligence"
        return headers


# Ordered by how likely they are to be usable without payment.
SPECS: dict[str, ProviderSpec] = {
    "groq": ProviderSpec(
        name="groq",
        base_url="https://api.groq.com/openai/v1",
        # Verified live against Groq on 2026-08-29. An earlier guess of
        # "qwen/qwen3-32b" 404'd -- vendor model ids drift, which is why the
        # 404 handler below lists what the account can actually see.
        default_model="qwen/qwen3.8-27b",
        env_key="GROQ_API_KEY",
        docs="https://console.groq.com/keys",
        free_tier=True,
    ),
    "openrouter": ProviderSpec(
        name="openrouter",
        base_url="https://openrouter.ai/api/v1",
        # NOT verified live -- no OpenRouter key was available. ":free"
        # variants cost nothing but are rate-limited and retired often, so
        # expect to set OPENROUTER_MODEL.
        default_model="qwen/qwen3-8b:free",
        env_key="OPENROUTER_API_KEY",
        docs="https://openrouter.ai/keys",
        free_tier=True,
    ),
    "gemini": ProviderSpec(
        name="gemini",
        # Google's OpenAI-compatible surface, so it needs no separate SDK.
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        default_model="gemini-2.5-flash",
        env_key="GEMINI_API_KEY",
        docs="https://aistudio.google.com/app/apikey",
        free_tier=True,
    ),
    "openai": ProviderSpec(
        name="openai",
        base_url="https://api.openai.com/v1",
        default_model="gpt-4o-mini",
        env_key="OPENAI_API_KEY",
        docs="https://platform.openai.com/api-keys",
    ),
}


class ProviderError(RuntimeError):
    """A vendor call failed. Carries whether a retry could plausibly help."""

    def __init__(self, message: str, *, retryable: bool, status: int | None = None) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.status = status


class OpenAICompatibleProvider:
    """One vendor behind an OpenAI-shaped chat-completions endpoint."""

    def __init__(self, spec: ProviderSpec, api_key: str, model: str | None = None) -> None:
        if not api_key:
            raise ValueError(
                f"{spec.name} selected but {spec.env_key} is empty. "
                f"Get a key at {spec.docs}, or use LLM_PROVIDER=offline."
            )
        self._spec = spec
        self._api_key = api_key
        self.name = spec.name
        self.model = model or spec.default_model
        self._client = httpx.Client(timeout=REQUEST_TIMEOUT_S)

    def generate(self, prompt: str, *, max_tokens: int = 512) -> str:
        try:
            response = self._client.post(
                f"{self._spec.base_url}/chat/completions",
                headers=self._spec.headers(self._api_key),
                json={
                    "model": self.model,
                    "messages": [{"role": "user", "content": prompt}],
                    "max_tokens": max_tokens,
                    # Low but non-zero: the agents write short analytical prose,
                    # and 0.0 makes repeated sections read identically.
                    "temperature": 0.3,
                },
            )
        except httpx.TimeoutException as exc:
            raise ProviderError(f"{self.name} timed out", retryable=True) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"{self.name} transport error: {exc}", retryable=True) from exc

        if response.status_code == 429:
            raise ProviderError(
                f"{self.name} rate limited (429). Free tiers are tight; the "
                f"router will fail over if another key is configured.",
                retryable=True,
                status=429,
            )
        if response.status_code in (500, 502, 503, 504):
            raise ProviderError(
                f"{self.name} upstream error {response.status_code}",
                retryable=True,
                status=response.status_code,
            )
        if response.status_code == 401:
            raise ProviderError(
                f"{self.name} rejected the key in {self._spec.env_key} (401). "
                f"Check it at {self._spec.docs}.",
                retryable=False,
                status=401,
            )
        if response.status_code == 404:
            # Distinguished from auth failure on purpose: a retired model id is
            # the most common cause and looks nothing like a bad key. The
            # available list is fetched so the fix is copy-pasteable rather
            # than a docs hunt -- this exact failure cost a debugging round.
            available = self._list_models()
            hint = (
                f" Models this key can see: {', '.join(available)}."
                if available
                else f" See {self._spec.docs}."
            )
            raise ProviderError(
                f"{self.name} has no model {self.model!r} (404). Set "
                f"{self._spec.name.upper()}_MODEL to a current id.{hint}",
                retryable=False,
                status=404,
            )
        if response.status_code >= 400:
            raise ProviderError(
                f"{self.name} returned {response.status_code}: {response.text[:200]}",
                retryable=False,
                status=response.status_code,
            )

        payload = response.json()
        try:
            content = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderError(
                f"{self.name} returned an unexpected response shape: "
                f"{str(payload)[:200]}",
                retryable=False,
            ) from exc

        if not content or not content.strip():
            # Some models emit reasoning tokens and an empty content field when
            # max_tokens is hit. Report it rather than passing an empty
            # narrative into a report.
            raise ProviderError(
                f"{self.name} returned empty content (finish_reason="
                f"{payload.get('choices', [{}])[0].get('finish_reason')}). "
                f"Try raising max_tokens.",
                retryable=False,
            )
        return content

    def _list_models(self, limit: int = 12) -> list[str]:
        """Model ids this key can reach. Best-effort; never raises."""
        try:
            response = self._client.get(
                f"{self._spec.base_url}/models",
                headers=self._spec.headers(self._api_key),
                timeout=10.0,
            )
            if response.status_code != 200:
                return []
            ids = sorted(m["id"] for m in response.json().get("data", []))
        except Exception:  # noqa: BLE001 - diagnostics must not mask the 404
            return []
        # Chat models only: whisper/guard/tts entries are noise in this hint.
        chat = [
            i for i in ids
            if not any(x in i for x in ("whisper", "guard", "tts", "orpheus", "embed"))
        ]
        return (chat or ids)[:limit]

    def close(self) -> None:
        self._client.close()


def available_providers(settings) -> list[str]:
    """Provider names that have a key configured, cheapest first."""
    keys = {
        "groq": settings.groq_api_key,
        "openrouter": settings.openrouter_api_key,
        "gemini": settings.gemini_api_key,
        "openai": settings.openai_api_key,
    }
    return [name for name in SPECS if keys.get(name)]
