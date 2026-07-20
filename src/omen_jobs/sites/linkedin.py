"""LinkedIn job discovery.

Uses LinkedIn's public guest endpoints - the ones served to signed-out
visitors - rather than a logged-in session. That choice is deliberate:
scraping while authenticated puts the user's own account at risk, and
these endpoints return the same postings without it.

Unlike the ATS boards, LinkedIn has a real search index, so this is the
first source that can be asked "product manager roles in Hyderabad"
directly instead of polling a list of employers.

Two calls per job: the search returns cards, and the description needs a
second fetch. Those are paced deliberately - this is somebody else's
service being used politely, and a burst of parallel requests is both
rude and the fastest way to get blocked.
"""

from __future__ import annotations

import asyncio
import html
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from omen_jobs.core.exceptions import InterventionReason, InterventionRequired, SiteError
from omen_jobs.core.logging import get_logger
from omen_jobs.models.job import Job, JobStatus, WorkMode
from omen_jobs.sites.base import SearchCriteria, SiteCapabilities, SitePlugin
from omen_jobs.sites.http import html_to_text

log = get_logger(__name__)

SEARCH_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
POSTING_URL = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}"

# LinkedIn pages this endpoint in blocks of ten.
PAGE_SIZE = 10
# Kept small on purpose. Each result costs a second request for its
# description, so a wide search turns into a lot of traffic quickly.
MAX_PAGES = 3
# Between requests. Deliberately slow: nine keywords over four pages at
# 1.2s was enough to earn a 429 on the first run.
REQUEST_DELAY = 3.0
# LinkedIn's search is semantic - "Product Manager" already returns the
# senior, lead, and principal variants - so sending every configured
# keyword multiplies the request count for almost no extra coverage.
MAX_QUERIES = 2

_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

_CARD = re.compile(
    r'data-entity-urn="urn:li:jobPosting:(?P<id>\d+)".*?'
    r'base-search-card__title"?>\s*(?P<title>[^<]+).*?'
    r'base-search-card__subtitle"?>\s*(?:<a[^>]*>)?\s*(?P<company>[^<]+).*?'
    r'job-search-card__location"?>\s*(?P<location>[^<]+)',
    re.DOTALL,
)
_POSTED = re.compile(r'datetime="(?P<date>\d{4}-\d{2}-\d{2})"')
_TITLE_IN_POSTING = re.compile(r'topcard__title"?>\s*([^<]+)')


class LinkedInPlugin(SitePlugin):
    """Searches LinkedIn's public job index.

    Args:
        client: Injected HTTP client, which is the seam tests use.
        max_pages: How many pages of ten to walk.
        delay_seconds: Pause between requests.
    """

    slug = "linkedin"
    name = "LinkedIn"
    capabilities = SiteCapabilities(
        can_search=True,
        can_apply=False,      # Easy Apply needs a session; not implemented
        needs_login=False,    # the guest endpoints do not require one
        needs_browser=False,
        board_based=False,    # a real search index, not per-company boards
    )

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        max_pages: int = MAX_PAGES,
        delay_seconds: float = REQUEST_DELAY,
    ) -> None:
        self._client = client
        self._owns_client = client is None
        self._max_pages = max(1, max_pages)
        self._delay = delay_seconds
        self._rate_limited = False

    async def _ensure_client(self) -> httpx.AsyncClient:
        """Return the HTTP client, creating one on first use."""
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=30.0,
                headers={"User-Agent": _BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"},
                follow_redirects=True,
            )
        return self._client

    async def search(self, criteria: SearchCriteria) -> list[Job]:
        """Search LinkedIn for each configured keyword and location.

        Args:
            criteria: The user's search filters.

        Returns:
            Matching jobs, deduplicated and capped.

        Raises:
            SiteError: If LinkedIn refuses the request outright.
            InterventionRequired: If LinkedIn asks for a sign-in, which
                means the guest endpoint is no longer serving this run.
        """
        keywords = _collapse_keywords(criteria.keywords)
        locations = [loc for loc in criteria.locations if loc.strip()][:1] or ["India"]

        found: dict[str, Job] = {}
        for keyword in keywords:
            for location in locations:
                for page in range(self._max_pages):
                    if self._rate_limited:
                        break
                    cards = await self._search_page(keyword, location, page * PAGE_SIZE)
                    if not cards:
                        break
                    for card in cards:
                        found.setdefault(card["id"], self._to_job(card))
                    if len(found) >= criteria.max_results * 3:
                        break

        log.info(
            "linkedin.cards", unique=len(found), keywords=len(keywords),
            locations=len(locations),
        )

        # Filter on what the card already tells us before paying for a
        # description fetch, which is the expensive half.
        shortlist = [
            job for job in found.values()
            if criteria.matches_keyword(job.title)
            and criteria.matches_location(job.location)
            and not criteria.is_blocked(job.company)
            and criteria.is_fresh(job.posted_at)
        ][: criteria.max_results]

        enriched: list[Job] = []
        for job in shortlist:
            description = await self._fetch_description(job.external_id)
            if description:
                job.description = description
                job.status = JobStatus.EXTRACTED
                job.content_hash = job.compute_content_hash()
            enriched.append(job)

        log.info("linkedin.search_complete", shortlisted=len(shortlist), returned=len(enriched))
        return enriched

    async def _search_page(self, keyword: str, location: str, start: int) -> list[dict[str, str]]:
        """Fetch and parse one page of search results."""
        client = await self._ensure_client()
        await asyncio.sleep(self._delay)

        try:
            response = await client.get(
                SEARCH_URL,
                params={"keywords": keyword, "location": location, "start": start},
            )
        except httpx.HTTPError as exc:
            raise SiteError(
                "LinkedIn search request failed", site=self.slug, detail=str(exc)
            ) from exc

        if response.status_code == 429:
            # Back off once, then give up on this page and keep whatever
            # was already found. A rate limit partway through should cost
            # the remaining pages, not the entire search.
            log.warning("linkedin.rate_limited", start=start, backing_off=True)
            await asyncio.sleep(self._delay * 8)
            try:
                response = await client.get(
                    SEARCH_URL,
                    params={"keywords": keyword, "location": location, "start": start},
                )
            except httpx.HTTPError:
                return []
            if response.status_code == 429:
                self._rate_limited = True
                return []
        if response.status_code in (401, 403, 999):
            raise InterventionRequired(
                "LinkedIn is asking for a sign-in rather than serving the "
                "public job search. Nothing here works around that.",
                reason=InterventionReason.LOGIN_REQUIRED,
                site=self.slug,
                status=response.status_code,
            )
        if response.status_code != 200:
            raise SiteError(
                f"LinkedIn returned HTTP {response.status_code}",
                site=self.slug,
                status=response.status_code,
            )

        return _parse_cards(response.text)

    async def _fetch_description(self, job_id: str) -> str:
        """Fetch one posting's description, returning "" on failure."""
        client = await self._ensure_client()
        await asyncio.sleep(self._delay)
        try:
            response = await client.get(POSTING_URL.format(job_id=job_id))
            if response.status_code != 200:
                return ""
            return _extract_description(response.text)
        except httpx.HTTPError as exc:
            log.warning("linkedin.description_failed", job_id=job_id, error=str(exc))
            return ""

    def _to_job(self, card: dict[str, str]) -> Job:
        """Build a job from a parsed search card."""
        location = card.get("location", "")
        return Job(
            site=self.slug,
            external_id=card["id"],
            title=card.get("title", ""),
            company=card.get("company", "") or "unknown",
            location=location,
            url=f"https://www.linkedin.com/jobs/view/{card['id']}/",
            posted_at=_parse_posted(card.get("posted", "")),
            work_mode=_work_mode(location, card.get("title", "")),
        )

    async def close(self) -> None:
        """Close the HTTP client, if this instance created it."""
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None


def _collapse_keywords(keywords: tuple[str, ...] | list[str]) -> list[str]:
    """Reduce configured keywords to a few distinct queries.

    LinkedIn's search is semantic, so "Product Manager" already surfaces
    the senior, lead, group, and principal variants. Sending all nine
    multiplies the request count for almost no extra coverage - and cost
    a 429 on the first real run.

    Args:
        keywords: The configured search keywords.

    Returns:
        At most :data:`MAX_QUERIES` queries, shortest first, dropping any
        that merely extend one already included.
    """
    # Configured order, not shortest-first: the user lists their primary
    # title first, and sorting by length picked "Product Lead" over
    # "Product Manager" purely because it is three characters shorter.
    seen: set[str] = set()
    cleaned: list[str] = []
    for keyword in keywords:
        item = keyword.strip()
        if item and item.lower() not in seen:
            seen.add(item.lower())
            cleaned.append(item)

    if not cleaned:
        return ["Product Manager"]

    queries: list[str] = []
    for candidate in cleaned:
        lowered = candidate.lower()
        # "Senior Product Manager" adds nothing once "Product Manager" is
        # being searched - LinkedIn returns the seniority variants anyway.
        if any(existing.lower() in lowered for existing in queries):
            continue
        queries.append(candidate)
        if len(queries) >= MAX_QUERIES:
            break
    return queries


def _parse_cards(markup: str) -> list[dict[str, str]]:
    """Extract job cards from a search results page."""
    cards: list[dict[str, str]] = []
    dates = _POSTED.findall(markup)

    for index, match in enumerate(_CARD.finditer(markup)):
        cards.append(
            {
                "id": match.group("id"),
                "title": html.unescape(match.group("title").strip()),
                "company": html.unescape(match.group("company").strip()),
                "location": html.unescape(match.group("location").strip()),
                "posted": dates[index] if index < len(dates) else "",
            }
        )
    return cards


def _extract_description(markup: str) -> str:
    """Pull the description text out of a posting page."""
    match = re.search(
        r'(?:show-more-less-html__markup|description__text)(.*?)'
        r'(?:</section>|show-more-less-html__button)',
        markup,
        re.DOTALL,
    )
    body = match.group(1) if match else markup
    text = html_to_text(body)
    # A page that fell back to the whole document is mostly navigation
    # chrome; better to store nothing than to score against boilerplate.
    return text if 120 < len(text) < 20000 else ""


def _parse_posted(value: str) -> datetime | None:
    """Parse a card's posted date."""
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=UTC)
    except ValueError:
        return None


def _work_mode(location: str, title: str) -> WorkMode:
    """Infer the arrangement from the card's text."""
    haystack = f"{location} {title}".lower()
    if "hybrid" in haystack:
        return WorkMode.HYBRID
    if "remote" in haystack:
        return WorkMode.REMOTE
    if location.strip():
        return WorkMode.ONSITE
    return WorkMode.UNKNOWN


__all__ = ["LinkedInPlugin"]
