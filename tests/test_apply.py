"""Tests for assisted application staging.

Nothing here submits anything, which is also true of the code under test.
What matters is that the guards hold: the daily quota is enforced, a
duplicate application is refused, and submission is recorded only when
the user says so rather than inferred from a page.
"""

from __future__ import annotations

from typing import Any

import pytest

from omen_jobs.apply import ApplyService
from omen_jobs.core.exceptions import InterventionRequired
from omen_jobs.models.application import Application, ApplicationStatus
from omen_jobs.models.document import Document, DocumentType
from omen_jobs.models.job import Job, JobStatus
from omen_jobs.storage.unit_of_work import UnitOfWork


class FakeTracker:
    """Controls whether the quota allows another submission."""

    def __init__(self, *, allowed: bool = True, remaining: int = 5) -> None:
        self._allowed = allowed
        self._remaining = remaining

    def can_submit_today(self) -> bool:
        return self._allowed

    def remaining_today(self) -> int:
        return self._remaining


def make_job() -> Job:
    """A queued job ready to apply to."""
    return Job(
        site="greenhouse",
        external_id="1",
        title="Lead Product Manager",
        company="Zenoti",
        location="Hyderabad, India",
        url="https://job-boards.greenhouse.io/zenoti/jobs/1",
        description="Own the roadmap. " * 12,
        status=JobStatus.QUEUED,
    )


def build(uow: UnitOfWork, profile: Any, settings: Any, **kwargs: Any) -> ApplyService:
    """Construct the service with a controllable tracker."""
    return ApplyService(uow, FakeTracker(**kwargs), profile, settings)


def test_preparing_stages_a_draft(
    uow: UnitOfWork, sample_profile: Any, settings: Any
) -> None:
    """An application row exists before the browser opens.

    An interrupted run must leave a trace rather than a silent gap.
    """
    job = uow.jobs.upsert(make_job())
    packet = build(uow, sample_profile, settings).prepare(job)

    assert packet.application is not None
    assert packet.application.status is ApplicationStatus.DRAFT
    assert uow.applications.total() == 1


def test_answers_come_from_the_profile(
    uow: UnitOfWork, sample_profile: Any, settings: Any
) -> None:
    """The reusable form answers are populated."""
    job = uow.jobs.upsert(make_job())
    answers = build(uow, sample_profile, settings).prepare(job).answers

    assert answers["Full name"] == "Test User"
    assert answers["Email"] == "test@example.com"
    assert "Notice period" in answers


def test_whole_year_counts_are_not_rendered_as_decimals(
    uow: UnitOfWork, sample_profile: Any, settings: Any
) -> None:
    """"18.0" pasted into a form looks like a mistake."""
    job = uow.jobs.upsert(make_job())
    answers = build(uow, sample_profile, settings).prepare(job).answers
    assert answers["Years of experience"] == "3"


def test_quota_exhaustion_stops_the_run(
    uow: UnitOfWork, sample_profile: Any, settings: Any
) -> None:
    """The daily cap is a limit, not a suggestion."""
    job = uow.jobs.upsert(make_job())
    service = build(uow, sample_profile, settings, allowed=False)

    with pytest.raises(InterventionRequired) as exc_info:
        service.prepare(job)
    assert "limit" in str(exc_info.value).lower()


def test_applying_twice_is_refused(
    uow: UnitOfWork, sample_profile: Any, settings: Any
) -> None:
    """A second application to the same role reads as carelessness."""
    job = uow.jobs.upsert(make_job())
    assert job.id is not None
    uow.applications.create(
        Application(job_id=job.id, status=ApplicationStatus.SUBMITTED)
    )

    with pytest.raises(InterventionRequired):
        build(uow, sample_profile, settings).prepare(job)


def test_a_draft_application_can_be_resumed(
    uow: UnitOfWork, sample_profile: Any, settings: Any
) -> None:
    """An abandoned attempt is picked up rather than duplicated."""
    job = uow.jobs.upsert(make_job())
    service = build(uow, sample_profile, settings)

    first = service.prepare(job)
    second = service.prepare(job)

    assert first.application is not None and second.application is not None
    assert first.application.id == second.application.id
    assert uow.applications.total() == 1


def test_a_missing_resume_is_warned_about(
    uow: UnitOfWork, sample_profile: Any, settings: Any
) -> None:
    """Applying with no tailored resume is possible but flagged."""
    job = uow.jobs.upsert(make_job())
    packet = build(uow, sample_profile, settings).prepare(job)

    assert packet.resume_path is None
    assert any("omen tailor" in w for w in packet.warnings)


def test_the_newest_resume_version_is_chosen(
    uow: UnitOfWork, sample_profile: Any, settings: Any, tmp_path: Any
) -> None:
    """v3 is attached, not v1."""
    job = uow.jobs.upsert(make_job())
    assert job.id is not None
    for version in (1, 2, 3):
        uow.documents.create(
            Document(
                job_id=job.id,
                document_type=DocumentType.RESUME,
                version=version,
                path=tmp_path / f"resume-v{version}.pdf",
            )
        )

    packet = build(uow, sample_profile, settings).prepare(job)
    assert packet.resume_path is not None
    assert packet.resume_path.name == "resume-v3.pdf"


def test_confirming_submission_records_it(
    uow: UnitOfWork, sample_profile: Any, settings: Any
) -> None:
    """Submission is recorded from the user's word, never inferred."""
    job = uow.jobs.upsert(make_job())
    service = build(uow, sample_profile, settings)
    packet = service.prepare(job)

    service.mark_submitted(packet)

    assert job.id is not None
    stored = uow.applications.get_for_job(job.id)
    assert stored is not None
    assert stored.status is ApplicationStatus.SUBMITTED
    refreshed = uow.jobs.get(job.id)
    assert refreshed is not None
    assert refreshed.status is JobStatus.APPLIED


def test_submission_is_dated_so_the_quota_counts_it(
    uow: UnitOfWork, sample_profile: Any, settings: Any
) -> None:
    """A submitted application must consume today's quota.

    The quota query counts rows with a submitted_at date. Leaving it null
    marks the application submitted everywhere the user can see while the
    daily cap silently never counts it, so the limit would never trip no
    matter how many were sent.
    """
    job = uow.jobs.upsert(make_job())
    service = build(uow, sample_profile, settings)
    service.mark_submitted(service.prepare(job))

    assert job.id is not None
    stored = uow.applications.get_for_job(job.id)
    assert stored is not None
    assert stored.submitted_at is not None
    assert uow.applications.count_submitted_on() == 1


def test_abandoning_leaves_it_a_draft(
    uow: UnitOfWork, sample_profile: Any, settings: Any
) -> None:
    """A job not actually applied to must be offered again."""
    job = uow.jobs.upsert(make_job())
    service = build(uow, sample_profile, settings)
    packet = service.prepare(job)

    service.mark_abandoned(packet)

    assert job.id is not None
    stored = uow.applications.get_for_job(job.id)
    assert stored is not None
    assert stored.status is ApplicationStatus.DRAFT
    refreshed = uow.jobs.get(job.id)
    assert refreshed is not None
    assert refreshed.status is JobStatus.QUEUED
