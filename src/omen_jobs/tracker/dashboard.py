"""Dashboard aggregation and the daily application quota.

The quota check lives here rather than in the site plugins so the limit is
enforced once, globally, regardless of which site a run targets.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from omen_jobs.models.application import ApplicationStatus
from omen_jobs.models.job import JobStatus
from omen_jobs.storage.unit_of_work import UnitOfWork


@dataclass(frozen=True, slots=True)
class DashboardStats:
    """A point-in-time snapshot of job-search progress."""

    total_jobs: int = 0
    high_match_jobs: int = 0
    jobs_by_status: dict[str, int] = field(default_factory=dict)

    total_applications: int = 0
    applications_by_status: dict[str, int] = field(default_factory=dict)
    submitted: int = 0
    pending: int = 0
    needs_intervention: int = 0
    interviews: int = 0
    rejected: int = 0
    offers: int = 0

    average_score: float | None = None
    documents_by_type: dict[str, int] = field(default_factory=dict)
    submitted_today: int = 0
    daily_limit: int = 0
    unresolved_errors: int = 0

    @property
    def remaining_today(self) -> int:
        """Submissions still permitted today under the configured cap."""
        return max(0, self.daily_limit - self.submitted_today)


class TrackerService:
    """Computes dashboard statistics and enforces the daily quota.

    Args:
        uow: Unit of work providing repository access.
        daily_limit: Maximum submissions permitted per UTC day.
        high_match_threshold: Score at or above which a job is "high match".
    """

    def __init__(
        self,
        uow: UnitOfWork,
        *,
        daily_limit: int = 10,
        high_match_threshold: float = 70.0,
    ) -> None:
        self._uow = uow
        self._daily_limit = daily_limit
        self._high_match_threshold = high_match_threshold

    def stats(self) -> DashboardStats:
        """Compute a full dashboard snapshot.

        Returns:
            A populated :class:`DashboardStats`.
        """
        jobs_by_status = self._uow.jobs.count_by_status()
        apps_by_status = self._uow.applications.count_by_status()
        submitted_today = self._uow.applications.count_submitted_on()

        high_match = len(
            self._uow.jobs.list_top_scoring(
                min_score=self._high_match_threshold, limit=10_000
            )
        )
        pending = sum(
            apps_by_status.get(status.value, 0)
            for status in (
                ApplicationStatus.DRAFT,
                ApplicationStatus.FORM_FILLED,
                ApplicationStatus.AWAITING_REVIEW,
            )
        )

        return DashboardStats(
            total_jobs=self._uow.jobs.total(),
            high_match_jobs=high_match,
            jobs_by_status=jobs_by_status,
            total_applications=self._uow.applications.total(),
            applications_by_status=apps_by_status,
            submitted=apps_by_status.get(ApplicationStatus.SUBMITTED.value, 0),
            pending=pending,
            needs_intervention=apps_by_status.get(
                ApplicationStatus.NEEDS_INTERVENTION.value, 0
            ),
            interviews=apps_by_status.get(ApplicationStatus.INTERVIEW.value, 0),
            rejected=apps_by_status.get(ApplicationStatus.REJECTED.value, 0),
            offers=apps_by_status.get(ApplicationStatus.OFFER.value, 0),
            average_score=self._uow.analyses.average_score(),
            documents_by_type=self._uow.documents.count_by_type(),
            submitted_today=submitted_today,
            daily_limit=self._daily_limit,
            unresolved_errors=self._uow.errors.total_unresolved(),
        )

    def can_submit_today(self) -> bool:
        """Whether another submission is permitted under today's quota."""
        return self._uow.applications.count_submitted_on() < self._daily_limit

    def remaining_today(self) -> int:
        """How many submissions remain permitted today."""
        used = self._uow.applications.count_submitted_on()
        return max(0, self._daily_limit - used)

    def queued_jobs(self, *, limit: int = 25) -> list:
        """Return jobs that passed scoring and await application.

        Args:
            limit: Maximum jobs to return.

        Returns:
            Jobs in the ``QUEUED`` status.
        """
        return self._uow.jobs.list_by_status(JobStatus.QUEUED, limit=limit)


__all__ = ["DashboardStats", "TrackerService"]
