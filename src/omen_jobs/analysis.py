"""Analysis orchestration.

Selects which jobs need scoring, runs the analyzer, and persists results.

Re-analysing a job costs money and returns the same answer, so a job is
skipped when a current analysis already exists. "Current" means the stored
analysis was produced from the same job content: if the posting has been
edited since, the old score is stale and the job is re-scored.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from omen_jobs.ai.analyzer import JobAnalyzer
from omen_jobs.core.logging import get_logger
from omen_jobs.models.analysis import JobAnalysis
from omen_jobs.models.job import Job, JobStatus
from omen_jobs.storage.unit_of_work import UnitOfWork

log = get_logger(__name__)

# Statuses a job can be re-examined from. QUEUED is included deliberately:
# without it a job that once cleared the threshold could never be
# re-scored, so `--force` would silently do nothing and an edited posting
# would keep its stale score forever. APPLIED and SKIPPED are terminal.
_ANALYSABLE_STATUSES = (
    JobStatus.EXTRACTED,
    JobStatus.DISCOVERED,
    JobStatus.ANALYZED,
    JobStatus.QUEUED,
)


@dataclass(slots=True)
class AnalysisReport:
    """The outcome of an analysis run.

    Args:
        analysed: Jobs scored in this run, with their analyses.
        skipped: Jobs that already had a current analysis.
        failed: Jobs whose analysis could not be produced.
    """

    analysed: list[tuple[Job, JobAnalysis]] = field(default_factory=list)
    skipped: int = 0
    failed: list[Job] = field(default_factory=list)

    @property
    def total_analysed(self) -> int:
        """How many jobs were scored."""
        return len(self.analysed)

    def recommended(self, threshold: float) -> list[tuple[Job, JobAnalysis]]:
        """Jobs clearing the application threshold, best first."""
        passing = [
            (job, analysis)
            for job, analysis in self.analysed
            if analysis.is_recommended(threshold)
        ]
        return sorted(passing, key=lambda pair: pair[1].score, reverse=True)


class AnalysisService:
    """Scores stored jobs and records the results.

    Args:
        uow: Unit of work owning the job and analysis repositories.
        analyzer: The configured analyzer.
        threshold: Score at or above which a job is queued to apply.
    """

    def __init__(
        self, uow: UnitOfWork, analyzer: JobAnalyzer, *, threshold: float = 70.0
    ) -> None:
        self._uow = uow
        self._analyzer = analyzer
        self._threshold = threshold

    def pending(self, *, limit: int = 100, force: bool = False) -> list[Job]:
        """Return jobs that need analysing.

        Args:
            limit: Maximum jobs to return.
            force: Re-analyse even jobs with a current analysis.

        Returns:
            Jobs with a usable description and no current analysis.
        """
        candidates: list[Job] = []
        for status in _ANALYSABLE_STATUSES:
            candidates.extend(self._uow.jobs.list_by_status(status, limit=limit))

        pending: list[Job] = []
        for job in candidates:
            if job.id is None or not job.has_description():
                continue
            if not force and not self._needs_analysis(job):
                continue
            pending.append(job)
            if len(pending) >= limit:
                break
        return pending

    def _needs_analysis(self, job: Job) -> bool:
        """Whether a job lacks a current analysis.

        A stored analysis is current only if it was produced from the same
        content, so an edited posting is re-scored rather than trusted.
        """
        assert job.id is not None
        existing = self._uow.analyses.latest_for_job(job.id)
        if existing is None:
            return True
        content_hash = job.content_hash or job.compute_content_hash()
        return existing.source_content_hash != content_hash

    async def run(self, *, limit: int = 100, force: bool = False) -> AnalysisReport:
        """Analyse pending jobs and persist the results.

        Args:
            limit: Maximum jobs to analyse.
            force: Re-analyse jobs that already have a current analysis.

        Returns:
            An :class:`AnalysisReport`.
        """
        report = AnalysisReport()
        jobs = self.pending(limit=limit, force=force)

        total_with_descriptions = sum(
            1
            for status in _ANALYSABLE_STATUSES
            for job in self._uow.jobs.list_by_status(status, limit=limit)
            if job.has_description()
        )
        report.skipped = max(0, total_with_descriptions - len(jobs))

        if not jobs:
            return report

        log.info("analysis.starting", jobs=len(jobs))
        results = await self._analyzer.analyze_many(jobs)

        with self._uow.transaction():
            for job, analysis in results:
                if analysis is None:
                    report.failed.append(job)
                    continue
                stored = self._uow.analyses.create(analysis)
                if job.id is not None:
                    self._uow.jobs.set_score(job.id, stored.score)
                    # QUEUED means "cleared the bar, ready to apply"; the
                    # rest stay ANALYZED so a later threshold change can
                    # re-promote them without re-paying for analysis.
                    new_status = (
                        JobStatus.QUEUED
                        if stored.is_recommended(self._threshold)
                        else JobStatus.ANALYZED
                    )
                    self._uow.jobs.update_status(job.id, new_status)
                report.analysed.append((job, stored))

        log.info(
            "analysis.complete",
            analysed=report.total_analysed,
            failed=len(report.failed),
            recommended=len(report.recommended(self._threshold)),
        )
        return report

    async def close(self) -> None:
        """Release the underlying AI client."""
        await self._analyzer.close()


__all__ = ["AnalysisReport", "AnalysisService"]
