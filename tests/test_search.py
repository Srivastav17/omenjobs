"""Tests for the search service.

Covers the two properties that matter above the plugin layer: results are
persisted without duplicating existing rows, and one broken site does not
take down the run.
"""

from __future__ import annotations

import pytest

from omen_jobs.core.exceptions import SiteError
from omen_jobs.models.job import Job, JobStatus
from omen_jobs.search import SearchService
from omen_jobs.sites.base import SearchCriteria, SitePlugin
from omen_jobs.storage.unit_of_work import UnitOfWork


class StubPlugin(SitePlugin):
    """Returns canned jobs, or raises, without touching a network."""

    def __init__(
        self, slug: str, jobs: list[Job] | None = None, error: Exception | None = None
    ) -> None:
        self.slug = slug
        self.name = slug
        self._jobs = jobs or []
        self._error = error
        self.closed = False

    async def search(self, criteria: SearchCriteria) -> list[Job]:
        if self._error is not None:
            raise self._error
        return list(self._jobs)

    async def close(self) -> None:
        self.closed = True


def make_job(site: str, external_id: str, title: str = "Backend Engineer") -> Job:
    """Build a job with enough description to count as extracted."""
    return Job(
        site=site,
        external_id=external_id,
        title=title,
        company="Acme",
        url=f"https://example.com/{external_id}",
        description="We need an engineer. " * 12,
        status=JobStatus.EXTRACTED,
    )


@pytest.fixture
def criteria() -> SearchCriteria:
    """Criteria that accept anything."""
    return SearchCriteria()


async def test_results_are_persisted(uow: UnitOfWork, criteria: SearchCriteria) -> None:
    """Everything a site returns lands in the database."""
    plugin = StubPlugin("greenhouse", [make_job("greenhouse", "1"), make_job("greenhouse", "2")])
    report = await SearchService(uow, [plugin]).run(criteria)

    assert report.total_found == 2
    assert report.total_new == 2
    assert uow.jobs.total() == 2


async def test_rerunning_a_search_does_not_duplicate(
    uow: UnitOfWork, criteria: SearchCriteria
) -> None:
    """A second run refreshes rows instead of creating new ones."""
    plugin = StubPlugin("greenhouse", [make_job("greenhouse", "1")])
    service = SearchService(uow, [plugin])

    first = await service.run(criteria)
    second = await service.run(criteria)

    assert first.total_new == 1
    # Found again, but not new - which is what "new" has to mean for the
    # dashboard number to be worth anything.
    assert second.total_found == 1
    assert second.total_new == 0
    assert uow.jobs.total() == 1


async def test_a_failing_site_does_not_stop_the_others(
    uow: UnitOfWork, criteria: SearchCriteria
) -> None:
    """Partial results beat no results."""
    good = StubPlugin("greenhouse", [make_job("greenhouse", "1")])
    bad = StubPlugin("lever", error=SiteError("board is gone", site="lever"))
    report = await SearchService(uow, [good, bad]).run(criteria)

    assert report.total_new == 1
    assert len(report.failed_sites) == 1
    assert report.failed_sites[0].slug == "lever"
    assert uow.jobs.total() == 1


async def test_an_unexpected_crash_is_contained(
    uow: UnitOfWork, criteria: SearchCriteria
) -> None:
    """A plugin bug is recorded, not propagated out of the run."""
    good = StubPlugin("greenhouse", [make_job("greenhouse", "1")])
    broken = StubPlugin("ashby", error=RuntimeError("boom"))
    report = await SearchService(uow, [good, broken]).run(criteria)

    assert report.total_new == 1
    assert len(report.failed_sites) == 1
    assert "RuntimeError" in report.failed_sites[0].error


async def test_no_plugins_yields_an_empty_report(
    uow: UnitOfWork, criteria: SearchCriteria
) -> None:
    """Nothing enabled is an empty result, not a failure."""
    report = await SearchService(uow, []).run(criteria)
    assert report.results == []
    assert report.total_found == 0


async def test_closing_releases_every_plugin(
    uow: UnitOfWork, criteria: SearchCriteria
) -> None:
    """Plugin resources are released even after a failed site."""
    good = StubPlugin("greenhouse", [make_job("greenhouse", "1")])
    bad = StubPlugin("lever", error=SiteError("gone", site="lever"))
    service = SearchService(uow, [good, bad])
    await service.run(criteria)
    await service.close()

    assert good.closed and bad.closed
