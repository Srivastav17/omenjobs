"""Job discovery.

Runs enabled site plugins and persists what they find. Sites are searched
concurrently because they are independent and every one of them is
network-bound; a slow board should not hold up the rest.

Persistence goes through the repository's upsert, so re-running a search
refreshes existing rows instead of duplicating them - and never overwrites
a score, status, or note that a later phase has already attached.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from omen_jobs.core.exceptions import OmenError, SiteError
from omen_jobs.core.logging import get_logger
from omen_jobs.models.job import Job
from omen_jobs.sites.base import SearchCriteria, SitePlugin
from omen_jobs.storage.unit_of_work import UnitOfWork

log = get_logger(__name__)


@dataclass(slots=True)
class SiteResult:
    """What one site contributed to a search.

    Args:
        slug: Site plugin slug.
        found: Jobs the site returned after its own filtering.
        new: How many were not already in the database.
        error: Failure message, if the site could not be searched.
    """

    slug: str
    found: int = 0
    new: int = 0
    error: str | None = None

    @property
    def ok(self) -> bool:
        """Whether the site completed without error."""
        return self.error is None


@dataclass(slots=True)
class SearchReport:
    """The outcome of a full search across every site.

    Args:
        results: Per-site outcomes, in the order the sites were run.
        jobs: Every job persisted by this run.
    """

    results: list[SiteResult] = field(default_factory=list)
    jobs: list[Job] = field(default_factory=list)

    @property
    def total_found(self) -> int:
        """Jobs returned across all sites, including known ones."""
        return sum(r.found for r in self.results)

    @property
    def total_new(self) -> int:
        """Jobs seen for the first time in this run."""
        return sum(r.new for r in self.results)

    @property
    def failed_sites(self) -> list[SiteResult]:
        """Sites that could not be searched."""
        return [r for r in self.results if not r.ok]


class SearchService:
    """Runs site plugins and stores their results.

    Args:
        uow: Unit of work owning the job repository.
        plugins: The site plugins to run.
    """

    def __init__(self, uow: UnitOfWork, plugins: list[SitePlugin]) -> None:
        self._uow = uow
        self._plugins = plugins

    async def run(self, criteria: SearchCriteria) -> SearchReport:
        """Search every plugin and persist the results.

        A site that fails is recorded in the report and does not stop the
        others: partial results from four sites beat no results because
        the fifth was down.

        Args:
            criteria: The user's search filters.

        Returns:
            A :class:`SearchReport` describing what was found and stored.
        """
        if not self._plugins:
            return SearchReport()

        gathered = await asyncio.gather(
            *(self._search_one(plugin, criteria) for plugin in self._plugins)
        )

        report = SearchReport()
        for result, jobs in gathered:
            # Writing happens here, on one thread, rather than inside the
            # concurrent tasks: SQLite connections are not shareable
            # across coroutines and the write is fast relative to the
            # network calls that produced these jobs.
            if jobs:
                result.new = self._persist(jobs, report)
            report.results.append(result)

        log.info(
            "search.complete",
            sites=len(report.results),
            found=report.total_found,
            new=report.total_new,
            failed=len(report.failed_sites),
        )
        return report

    async def _search_one(
        self, plugin: SitePlugin, criteria: SearchCriteria
    ) -> tuple[SiteResult, list[Job]]:
        """Search a single plugin, converting failure into a result."""
        result = SiteResult(slug=plugin.slug)
        try:
            jobs = await plugin.search(criteria)
        except SiteError as exc:
            log.warning("search.site_failed", site=plugin.slug, error=str(exc))
            result.error = exc.message
            return result, []
        except OmenError as exc:
            log.warning("search.site_failed", site=plugin.slug, error=str(exc))
            result.error = str(exc)
            return result, []
        except Exception as exc:  # unexpected: record it, keep the run alive
            log.exception("search.site_crashed", site=plugin.slug)
            result.error = f"{type(exc).__name__}: {exc}"
            return result, []

        result.found = len(jobs)
        return result, jobs

    def _persist(self, jobs: list[Job], report: SearchReport) -> int:
        """Upsert jobs and count how many were previously unseen.

        Args:
            jobs: Jobs from one site.
            report: Report to append the stored jobs to.

        Returns:
            The number of jobs that did not already exist.
        """
        repo = self._uow.jobs
        new_count = 0
        with self._uow.transaction():
            for job in jobs:
                if not repo.exists(job.site, job.external_id):
                    new_count += 1
                report.jobs.append(repo.upsert(job))
        return new_count

    async def close(self) -> None:
        """Release every plugin's resources."""
        for plugin in self._plugins:
            try:
                await plugin.close()
            except Exception as exc:  # pragma: no cover - best-effort teardown
                log.warning("search.close_failed", site=plugin.slug, error=str(exc))


__all__ = ["SearchReport", "SearchService", "SiteResult"]
