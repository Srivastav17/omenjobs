"""LLM client.

One interface over two providers. OpenAI is the default; Ollama keeps
every token on this machine. Both speak an OpenAI-compatible chat API, so
the difference reduces to a base URL, an auth header, and how each one is
asked for JSON.

Structured output is the only mode used here. Free-form text would need
parsing, and a parser that silently mis-reads a score is worse than a
request that fails loudly.
"""

from __future__ import annotations

import json
from typing import Any

import httpx

from omen_jobs.core.exceptions import AIError
from omen_jobs.core.logging import get_logger

log = get_logger(__name__)

# Retried: rate limits and transient server trouble. A 401 or a 400 never
# becomes valid by asking again.
_RETRYABLE_STATUS = frozenset({408, 409, 429, 500, 502, 503, 504})


class AIClient:
    """Talks to an OpenAI-compatible chat completions endpoint.

    Args:
        provider: ``openai`` or ``ollama``.
        base_url: Endpoint root, already resolved.
        api_key: Bearer token. Not required for Ollama.
        temperature: Sampling temperature.
        timeout_seconds: Per-request timeout.
        max_retries: Attempts for a retryable failure.
        client: Injected HTTP client, which is the seam tests use.
    """

    def __init__(
        self,
        *,
        provider: str = "openai",
        base_url: str = "https://api.openai.com/v1",
        api_key: str | None = None,
        temperature: float = 0.2,
        timeout_seconds: float = 180.0,
        max_retries: int = 3,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._provider = provider
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._temperature = temperature
        self._timeout = timeout_seconds
        self._max_retries = max(1, max_retries)
        self._client = client
        self._owns_client = client is None

    @classmethod
    def from_settings(cls, ai_settings: Any) -> AIClient:
        """Build a client from the ``ai`` settings section.

        Args:
            ai_settings: An :class:`AISettings` instance.

        Returns:
            A configured client.
        """
        key = ai_settings.api_key.get_secret_value() if ai_settings.api_key else None
        return cls(
            provider=ai_settings.provider,
            base_url=ai_settings.resolved_base_url(),
            api_key=key,
            temperature=ai_settings.temperature,
            timeout_seconds=ai_settings.request_timeout_seconds,
            max_retries=ai_settings.max_retries,
        )

    async def _ensure_client(self) -> httpx.AsyncClient:
        """Return the HTTP client, creating one on first use."""
        if self._client is None:
            headers = {"Content-Type": "application/json"}
            if self._api_key:
                headers["Authorization"] = f"Bearer {self._api_key}"
            self._client = httpx.AsyncClient(timeout=self._timeout, headers=headers)
        return self._client

    async def complete_json(
        self,
        *,
        model: str,
        system: str,
        user: str,
        schema: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Request a JSON object from the model.

        Args:
            model: Model identifier, e.g. ``gpt-4o-mini``.
            system: System prompt establishing the task and constraints.
            user: The content to reason about.
            schema: JSON Schema the reply must satisfy. Enforced by the
                provider where supported.

        Returns:
            The parsed JSON object.

        Raises:
            AIError: On transport failure, a non-retryable status, a reply
                that is not JSON, or exhaustion of every retry.
        """
        payload: dict[str, Any] = {
            "model": model,
            "temperature": self._temperature,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }

        if schema is not None and self._provider == "openai":
            # Strict mode makes the provider enforce the schema rather than
            # leaving us to validate and retry ourselves.
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "analysis", "strict": True, "schema": schema},
            }
        else:
            payload["response_format"] = {"type": "json_object"}

        body = await self._post("/chat/completions", payload)

        try:
            content = body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise AIError(
                "Model reply had no message content", model=model, detail=str(exc)
            ) from exc

        if content is None:
            raise AIError("Model returned an empty reply", model=model)

        try:
            parsed = json.loads(content)
        except json.JSONDecodeError as exc:
            raise AIError(
                "Model reply was not valid JSON",
                model=model,
                detail=str(exc),
                preview=str(content)[:200],
            ) from exc

        if not isinstance(parsed, dict):
            raise AIError("Model reply was not a JSON object", model=model)
        return parsed

    async def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        """POST JSON with retries, returning the decoded body."""
        client = await self._ensure_client()
        url = f"{self._base_url}{path}"
        last_detail = "unknown"

        for attempt in range(1, self._max_retries + 1):
            try:
                response = await client.post(url, json=payload)
            except httpx.HTTPError as exc:
                last_detail = f"{type(exc).__name__}: {exc}"
                log.warning("ai.request_failed", attempt=attempt, error=last_detail)
            else:
                if response.status_code == 200:
                    try:
                        return response.json()
                    except ValueError as exc:
                        raise AIError(
                            "Provider response was not JSON", detail=str(exc)
                        ) from exc

                detail = response.text[:300]
                if response.status_code not in _RETRYABLE_STATUS:
                    raise AIError(
                        f"AI request failed with HTTP {response.status_code}",
                        status=response.status_code,
                        detail=detail,
                    )
                last_detail = f"HTTP {response.status_code}: {detail}"
                log.warning(
                    "ai.retryable_status",
                    attempt=attempt,
                    status=response.status_code,
                )

            if attempt < self._max_retries:
                # Linear rather than exponential: rate-limit windows are
                # short, and a long sleep stalls a whole batch of jobs.
                await _sleep(2.0 * attempt)

        raise AIError(
            "AI request failed after every retry",
            attempts=self._max_retries,
            detail=last_detail,
        )

    async def close(self) -> None:
        """Close the HTTP client, but only if this instance created it."""
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None


async def _sleep(seconds: float) -> None:
    """Indirection so tests can patch out real waiting."""
    import asyncio

    await asyncio.sleep(seconds)


__all__ = ["AIClient"]
