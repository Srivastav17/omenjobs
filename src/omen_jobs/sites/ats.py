"""Base class for the ATS job boards.

Greenhouse, Lever, and Ashby all work the same way: each customer company
gets its own board, and that board is readable as public JSON. None of
them offers a global search index, so "search Greenhouse" is not a thing
that exists - the honest operation is "poll these companies' boards and
filter locally".

That shapes the design. Each plugin takes a configured list of board
slugs, fetches them concurrently, maps the site-specific payload onto
:class:`Job`, and lets the shared criteria do the filtering. Subclasses
supply only the two things that genuinely differ: the URL for a board and
how to read one posting out of that board's payload.
"""

from __future__ import annotations

import asyncio
from abc import abstractmethod
from typing import Any

from omen_jobs.core.exceptions import SiteError
from omen_jobs.core.logging import get_logger
from omen_jobs.models.job import Job, JobStatus
from omen_jobs.sites.base import SearchCriteria, SiteCapabilities, SitePlugin
from omen_jobs.sites.http import JsonApiClient

log = get_logger(__name__)

# Boards are independent, so they are fetched concurrently - but politely.
# Enough to keep a 30-board run fast, low enough not to look like abuse.
_MAX_CONCURRENT_BOARDS = 5


class AtsBoardPlugin(SitePlugin):
    """Polls per-company job boards exposed as public JSON.

    Args:
        boards: Company board slugs to poll, e.g. ``["stripe", "ramp"]``.
        client: Injected JSON client, which is the seam tests use.
    """

    capabilities = SiteCapabilities(
        can_search=True,
        can_apply=False,       # form filling arrives with the apply layer
        needs_login=False,
        needs_browser=False,
        board_based=True,
    )

    def __init__(
        self,
        boards: list[str] | tuple[str, ...] = (),
        *,
        client: JsonApiClient | None = None,
    ) -> None:
        self._boards = tuple(
            slug.strip().lower() for slug in boards if str(slug).strip()
        )
        self._client = client or JsonApiClient()

    @property
    def boards(self) -> tuple[str, ...]:
        """The configured company board slugs."""
        return self._boards

    @abstractmethod
    def board_url(self, board: str) -> str:
        """Return the JSON endpoint for one company board.

        Args:
            board: Company board slug.

        Returns:
            An absolute URL.
        """
        raise NotImplementedError

    @abstractmethod
    def parse_board(self, board: str, payload: Any) -> list[Job]:
        """Map a board's JSON payload onto jobs.

        Implementations skip postings they cannot map rather than raising:
        one malformed entry must not lose the other two hundred.

        Args:
            board: Company board slug the payload came from.
            payload: Decoded JSON from :meth:`board_url`.

        Returns:
            Every job on the board, unfiltered.
        """
        raise NotImplementedError

    async def search(self, criteria: SearchCriteria) -> list[Job]:
        """Poll every configured board and return matching jobs.

        A board that fails is logged and skipped. Failing the whole run
        because one company deleted its board would be the wrong trade.

        Args:
            criteria: The user's search filters.

        Returns:
            Matching jobs across all boards, capped at
            ``criteria.max_results``.

        Raises:
            SiteError: Only if no boards are configured at all, which is a
                configuration mistake rather than a runtime failure.
        """
        if not self._boards:
            raise SiteError(
                f"No company boards configured for {self.slug}. Add them under "
                f"sites.{self.slug}.boards in config/config.yaml - these sites "
                "publish one board per company and have no global search.",
                site=self.slug,
            )

        semaphore = asyncio.Semaphore(_MAX_CONCURRENT_BOARDS)

        async def fetch(board: str) -> list[Job]:
            async with semaphore:
                try:
                    payload = await self._client.get_json(
                        self.board_url(board), site=self.slug
                    )
                    return self.parse_board(board, payload)
                except SiteError as exc:
                    log.warning(
                        "site.board_failed", site=self.slug, board=board, error=str(exc)
                    )
                    return []

        results = await asyncio.gather(*(fetch(board) for board in self._boards))

        matched: list[Job] = []
        seen: set[tuple[str, str]] = set()
        total = 0
        for board_jobs in results:
            for job in board_jobs:
                total += 1
                if job.dedup_key in seen or not criteria.accepts(job):
                    continue
                seen.add(job.dedup_key)
                matched.append(job)

        log.info(
            "site.search_complete",
            site=self.slug,
            boards=len(self._boards),
            scanned=total,
            matched=len(matched),
            returned=min(len(matched), criteria.max_results),
        )
        return matched[: criteria.max_results]

    async def close(self) -> None:
        """Close the underlying HTTP client."""
        await self._client.close()

    @staticmethod
    def _build_job(
        *,
        site: str,
        external_id: Any,
        title: str,
        company: str,
        url: str,
        **extra: Any,
    ) -> Job | None:
        """Construct a :class:`Job`, returning ``None`` if it is unusable.

        Postings missing a title, an id, or a URL cannot be applied to or
        deduplicated, so they are dropped at the boundary instead of
        becoming half-populated rows.

        Args:
            site: Plugin slug.
            external_id: The site's own posting identifier.
            title: Job title.
            company: Employer name.
            url: Canonical posting URL.
            extra: Any further :class:`Job` fields.

        Returns:
            A validated job, or ``None`` if required fields were absent.
        """
        # `is None` rather than falsiness: id 0 is a real identifier.
        if external_id is None or not str(external_id).strip():
            return None
        if not str(title).strip() or not str(url).strip():
            return None
        job = Job(
            site=site,
            external_id=str(external_id),
            title=str(title).strip(),
            company=str(company).strip() or site,
            url=str(url).strip(),
            **extra,
        )
        # Descriptions arrive with the listing on every ATS board, so a
        # job with a usable one is already extracted, not merely found.
        if job.has_description():
            job.status = JobStatus.EXTRACTED
            job.content_hash = job.compute_content_hash()
        return job


__all__ = ["AtsBoardPlugin"]
