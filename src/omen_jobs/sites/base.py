"""The site plugin contract.

Every job source implements :class:`SitePlugin`, whether it talks to a
JSON API or drives a browser. The pipeline above this layer only knows
about the interface, so adding a site never means touching the pipeline.

Two capabilities are declared separately because they are genuinely
independent: a site can support discovery without supporting application,
and the ATS boards support discovery through an API while their
application forms need a browser.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from omen_jobs.core.clock import utcnow
from omen_jobs.models.job import Job, WorkMode

# Remainders that still mean "remote from anywhere" once the word
# "remote" is stripped out, rather than naming a restricting region.
_GLOBAL_REMOTE_WORDS = frozenset(
    {"global", "globally", "worldwide", "anywhere", "any", "fully", "full time", "n a"}
)


@dataclass(frozen=True, slots=True)
class SearchCriteria:
    """What the user is looking for, independent of any one site.

    Args:
        keywords: Title/description terms; a job matching any one counts.
        locations: Location terms; a job matching any one counts.
        work_modes: Acceptable work arrangements.
        posted_within_days: Ignore postings older than this.
        max_results: Cap on jobs returned per site.
        blocked_companies: Lowercased company substrings to exclude.
    """

    keywords: tuple[str, ...] = ()
    locations: tuple[str, ...] = ()
    work_modes: tuple[WorkMode, ...] = ()
    posted_within_days: int = 30
    max_results: int = 50
    blocked_companies: tuple[str, ...] = ()

    @classmethod
    def from_settings(cls, search: object) -> SearchCriteria:
        """Build criteria from the ``search`` settings section.

        Args:
            search: A :class:`SearchSettings` instance.

        Returns:
            The equivalent immutable :class:`SearchCriteria`.
        """
        return cls(
            keywords=tuple(getattr(search, "keywords", ())),
            locations=tuple(getattr(search, "locations", ())),
            work_modes=tuple(getattr(search, "work_modes", ())),
            posted_within_days=getattr(search, "posted_within_days", 30),
            max_results=getattr(search, "max_results_per_site", 50),
            blocked_companies=tuple(getattr(search, "blocked_companies", ())),
        )

    def matches_keyword(self, title: str, description: str = "") -> bool:
        """Whether the posting's title matches a configured keyword.

        Only the title is matched, deliberately. Keywords here are role
        names, and almost every engineering job description mentions
        "product manager" somewhere - matching the body turns a search
        for PM roles into a search for jobs that work alongside one.

        With no keywords configured, everything matches: an empty filter
        is "no filter", not "match nothing".

        Args:
            title: The posting's title.
            description: Unused; accepted so callers need not care.

        Returns:
            ``True`` if the posting passes the keyword filter.
        """
        if not self.keywords:
            return True
        haystack = title.lower()
        return any(kw.strip().lower() in haystack for kw in self.keywords if kw.strip())

    def matches_location(self, location: str) -> bool:
        """Whether the location passes the filter.

        Remote is handled by region rather than as a blanket pass. A role
        advertised as "Remote - US" is not open to someone who cannot work
        in the US, and treating every remote posting as a match fills the
        database with jobs that cannot be applied to.

        The rules, in order:

        - A remote posting naming no region ("Remote", "Remote Global") is
          open to anyone and passes.
        - A remote posting naming a region passes only if that region is
          one the user listed.
        - A non-remote posting passes on a plain substring match.

        Args:
            location: The posting's location string.

        Returns:
            ``True`` if the posting passes the location filter.
        """
        if not self.locations:
            return True

        needle = location.lower()
        wanted = [loc.strip().lower() for loc in self.locations if loc.strip()]

        if "remote" in needle:
            # Strip the word itself so "Remote" alone reads as regionless.
            remainder = re.sub(r"\bremote\b", " ", needle)
            remainder = re.sub(r"[^a-z]+", " ", remainder).strip()
            if not remainder or remainder in _GLOBAL_REMOTE_WORDS:
                return True
            # "Remote" in the user's own list is a work mode, not a place.
            # Leaving it in would substring-match every regional remote
            # posting and defeat the whole check.
            regions = [loc for loc in wanted if loc != "remote"]
            return any(loc in needle for loc in regions)

        return any(loc in needle for loc in wanted)

    def is_blocked(self, company: str) -> bool:
        """Whether the company appears on the block list."""
        needle = company.strip().lower()
        return any(blocked in needle for blocked in self.blocked_companies)

    def is_fresh(self, posted_at: datetime | None) -> bool:
        """Whether a posting is recent enough to bother with.

        A posting with no date is kept. Some boards omit the field
        entirely, and discarding those would silently lose every job from
        an entire source.

        Args:
            posted_at: When the job was published, if known.

        Returns:
            ``True`` if the posting is within the freshness window.
        """
        if posted_at is None:
            return True
        cutoff = utcnow() - timedelta(days=self.posted_within_days)
        # Boards store aware UTC, but a naive value from a hand-built Job
        # would raise on comparison, so normalise rather than trust.
        stamp = posted_at if posted_at.tzinfo else posted_at.replace(tzinfo=UTC)
        return stamp >= cutoff

    def accepts(self, job: Job) -> bool:
        """Apply every filter to a job.

        Args:
            job: The candidate posting.

        Returns:
            ``True`` if the job should be kept.
        """
        if self.is_blocked(job.company):
            return False
        if not self.is_fresh(job.posted_at):
            return False
        if not self.matches_keyword(job.title, job.description):
            return False
        if not self.matches_location(job.location):
            return False
        if self.work_modes and job.work_mode is not WorkMode.UNKNOWN:
            return job.work_mode in self.work_modes
        return True


@dataclass(frozen=True, slots=True)
class SiteCapabilities:
    """What a plugin can actually do.

    Args:
        can_search: Discovery is implemented.
        can_apply: Application submission is implemented.
        needs_login: A persisted session is required to use it.
        needs_browser: Playwright is required, as opposed to plain HTTP.
        board_based: Discovery polls per-company boards rather than a
            global index, so it needs a configured company list.
    """

    can_search: bool = True
    can_apply: bool = False
    needs_login: bool = False
    needs_browser: bool = False
    board_based: bool = False


class SitePlugin(ABC):
    """Base class for every job source."""

    #: Stable identifier used in config, the database, and the CLI.
    slug: str = ""
    #: Human-readable name for display.
    name: str = ""
    #: What this plugin supports.
    capabilities: SiteCapabilities = SiteCapabilities()

    @abstractmethod
    async def search(self, criteria: SearchCriteria) -> list[Job]:
        """Find postings matching the criteria.

        Implementations return jobs in ``DISCOVERED`` or ``EXTRACTED``
        status depending on whether the source hands over descriptions in
        the same response.

        Args:
            criteria: The user's search filters.

        Returns:
            Matching jobs, at most ``criteria.max_results``.

        Raises:
            SiteError: If the source could not be queried.
        """
        raise NotImplementedError

    async def extract(self, job: Job) -> Job:
        """Fetch the full description for a job.

        The default is a no-op for sources that already return complete
        descriptions during search, which is true of every ATS board.

        Args:
            job: The job to enrich.

        Returns:
            The job, with a description if one was fetched.
        """
        return job

    async def close(self) -> None:
        """Release any resources the plugin holds."""

    def __repr__(self) -> str:
        return f"<{type(self).__name__} slug={self.slug!r}>"


__all__ = ["SearchCriteria", "SiteCapabilities", "SitePlugin"]
