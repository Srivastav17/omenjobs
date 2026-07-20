"""Shared HTTP plumbing for API-backed site plugins.

The ATS boards (Greenhouse, Lever, Ashby) all publish their listings as
public JSON, so those plugins need an HTTP client rather than a browser.
This module holds what they would otherwise each reinvent: a client with
sane timeouts, retry on the failures worth retrying, and the HTML-to-text
conversion every one of them needs because job descriptions arrive as
markup.
"""

from __future__ import annotations

import asyncio
import html
import re
from datetime import UTC, datetime
from typing import Any

import httpx

from omen_jobs.core.exceptions import SiteError
from omen_jobs.core.logging import get_logger

log = get_logger(__name__)

USER_AGENT = "omen-jobs/0.1 (+https://github.com/local/omen-jobs)"

# Status codes worth a second attempt: transient server trouble and rate
# limits. A 404 board or a 401 never becomes valid by asking again.
_RETRYABLE_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})

_SCRIPT_STYLE = re.compile(r"<(script|style)\b[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
_BLOCK_END = re.compile(r"</(p|div|li|h[1-6]|tr|section|article)>", re.IGNORECASE)
_LINE_BREAK = re.compile(r"<(br|hr)\s*/?>", re.IGNORECASE)
_LIST_ITEM = re.compile(r"<li\b[^>]*>", re.IGNORECASE)
_ANY_TAG = re.compile(r"<[^>]+>")
_BLANK_RUN = re.compile(r"\n{3,}")
_SPACE_RUN = re.compile(r"[ \t]{2,}")


def html_to_text(markup: str) -> str:
    """Convert a job description in HTML to readable plain text.

    Structure is preserved where it carries meaning - paragraph breaks and
    list bullets - because the AI layer downstream reads these
    descriptions, and a wall of collapsed text scores measurably worse
    than one that kept its requirement bullets intact.

    Args:
        markup: HTML, possibly entity-escaped, possibly already plain.

    Returns:
        Plain text with normalised whitespace.
    """
    if not markup:
        return ""
    # Greenhouse double-escapes: the JSON string contains &lt;p&gt; rather
    # than <p>, so unescape before any tag handling.
    text = html.unescape(markup)
    text = _SCRIPT_STYLE.sub(" ", text)
    text = _LIST_ITEM.sub("\n- ", text)
    text = _LINE_BREAK.sub("\n", text)
    text = _BLOCK_END.sub("\n\n", text)
    text = _ANY_TAG.sub("", text)
    text = html.unescape(text)
    text = text.replace("\xa0", " ").replace("\r\n", "\n").replace("\r", "\n")
    text = _SPACE_RUN.sub(" ", text)
    text = "\n".join(line.strip() for line in text.split("\n"))
    return _BLANK_RUN.sub("\n\n", text).strip()


def epoch_ms_to_utc(value: Any) -> datetime | None:
    """Convert a millisecond epoch timestamp to an aware UTC datetime.

    Args:
        value: Milliseconds since the epoch, as returned by Lever.

    Returns:
        An aware UTC datetime, or ``None`` if the value is unusable.
    """
    if not isinstance(value, (int, float)) or value <= 0:
        return None
    try:
        return datetime.fromtimestamp(value / 1000, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None


def iso_to_utc(value: Any) -> datetime | None:
    """Parse an ISO-8601 timestamp into an aware UTC datetime.

    Naive timestamps are assumed to be UTC. Everything in this project
    stores UTC, so a naive value that silently kept local semantics would
    corrupt the daily-quota arithmetic.

    Args:
        value: An ISO-8601 string.

    Returns:
        An aware UTC datetime, or ``None`` if unparseable.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


class JsonApiClient:
    """An async HTTP client that returns parsed JSON and retries sensibly.

    Args:
        timeout_seconds: Per-request timeout.
        max_retries: Total attempts for a retryable failure.
        backoff_seconds: Base delay for exponential backoff.
        client: Injected client, which is the seam tests use.
    """

    def __init__(
        self,
        *,
        timeout_seconds: float = 30.0,
        max_retries: int = 3,
        backoff_seconds: float = 1.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._timeout = timeout_seconds
        self._max_retries = max(1, max_retries)
        self._backoff = backoff_seconds
        self._client = client
        self._owns_client = client is None

    async def _ensure_client(self) -> httpx.AsyncClient:
        """Return the client, creating one on first use."""
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self._timeout,
                headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                follow_redirects=True,
            )
        return self._client

    async def get_json(self, url: str, *, site: str) -> Any:
        """Fetch a URL and parse the response as JSON.

        Args:
            url: Absolute URL to fetch.
            site: Site slug, used for error context.

        Returns:
            The decoded JSON body.

        Raises:
            SiteError: On a non-retryable status, a body that is not JSON,
                or exhaustion of every retry.
        """
        client = await self._ensure_client()
        last_detail = "unknown"

        for attempt in range(1, self._max_retries + 1):
            try:
                response = await client.get(url)
            except httpx.HTTPError as exc:
                last_detail = f"{type(exc).__name__}: {exc}"
                log.warning(
                    "site.request_failed",
                    site=site,
                    url=url,
                    attempt=attempt,
                    error=last_detail,
                )
            else:
                if response.status_code == 200:
                    try:
                        return response.json()
                    except ValueError as exc:
                        raise SiteError(
                            "Response was not valid JSON",
                            site=site,
                            url=url,
                            detail=str(exc),
                        ) from exc

                if response.status_code not in _RETRYABLE_STATUS:
                    raise SiteError(
                        f"Request failed with HTTP {response.status_code}",
                        site=site,
                        url=url,
                        status=response.status_code,
                    )

                last_detail = f"HTTP {response.status_code}"
                log.warning(
                    "site.retryable_status",
                    site=site,
                    url=url,
                    attempt=attempt,
                    status=response.status_code,
                )

            if attempt < self._max_retries:
                await asyncio.sleep(self._backoff * (2 ** (attempt - 1)))

        raise SiteError(
            "Request failed after every retry",
            site=site,
            url=url,
            attempts=self._max_retries,
            detail=last_detail,
        )

    async def close(self) -> None:
        """Close the client, but only if this instance created it."""
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None


__all__ = [
    "USER_AGENT",
    "JsonApiClient",
    "epoch_ms_to_utc",
    "html_to_text",
    "iso_to_utc",
]
