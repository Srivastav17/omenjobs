"""Tests for the dashboard renderer and analysis orchestration."""

from __future__ import annotations

from typing import Any

import pytest

from omen_jobs.analysis import AnalysisService
from omen_jobs.models.analysis import JobAnalysis, Recommendation
from omen_jobs.models.job import Job, JobStatus
from omen_jobs.storage.unit_of_work import UnitOfWork
from omen_jobs.web import render
from omen_jobs.web.server import collect_rows


class FakeStats:
    """The two tracker fields the dashboard reads."""

    submitted_today = 0
    daily_limit = 10


def make_job(external_id: str = "1", title: str = "Senior Product Manager") -> Job:
    """A storable job with a usable description."""
    return Job(
        site="greenhouse",
        external_id=external_id,
        title=title,
        company="Acme",
        location="Hyderabad, India",
        url=f"https://example.com/{external_id}",
        description="Own the product roadmap. " * 12,
        status=JobStatus.EXTRACTED,
    )


def make_analysis(job_id: int, score: float = 78.0) -> JobAnalysis:
    """An analysis for a stored job."""
    return JobAnalysis(
        job_id=job_id,
        score=score,
        recommendation=Recommendation.APPLY,
        summary="Good fit overall.",
        strengths=["Deep product experience"],
        weaknesses=["No payments background"],
        missing_skills=["PCI DSS"],
        matched_keywords=["roadmap"],
        model_name="gpt-4o-mini",
    )


# --- Rendering ------------------------------------------------------------


def test_dashboard_renders_with_no_jobs() -> None:
    """An empty database explains what to run rather than showing a void."""
    html = render.dashboard(stats=FakeStats(), rows=[], threshold=70, analysed_count=0)
    assert "omen search" in html
    assert "<!doctype html>" in html


def test_dashboard_lists_jobs_and_scores() -> None:
    """A scored job shows its score and verdict."""
    job = make_job()
    job.id = 1
    html = render.dashboard(
        stats=FakeStats(), rows=[(job, make_analysis(1, 82))], threshold=70, analysed_count=1
    )
    assert "Senior Product Manager" in html
    assert "82" in html
    assert "apply" in html


def test_dashboard_marks_unscored_jobs() -> None:
    """A job with no analysis says so instead of implying a zero score."""
    job = make_job()
    job.id = 1
    html = render.dashboard(stats=FakeStats(), rows=[(job, None)], threshold=70, analysed_count=0)
    assert "not analysed" in html
    assert "omen analyze" in html


def test_dashboard_is_honest_about_unbuilt_stages() -> None:
    """Applying is labelled unbuilt rather than shown as a zero.

    A zero next to "Applied" reads as "nothing applied yet" rather than
    "this feature does not exist", which is the more misleading of the
    two readings. Tailoring is a real stage now and shows a real count,
    so it must NOT carry the unbuilt label any more.
    """
    html = render.dashboard(stats=FakeStats(), rows=[], threshold=70, analysed_count=0)
    assert "Applying &mdash; not built" in html
    assert "Tailoring &mdash; not built" not in html


def test_dashboard_reports_the_tailored_count() -> None:
    """Generated resumes appear in the pipeline and the tiles."""
    job = make_job()
    job.id = 1
    html = render.dashboard(
        stats=FakeStats(),
        rows=[(job, make_analysis(1, 82))],
        threshold=70,
        analysed_count=1,
        tailored_count=1,
    )
    assert "Tailored <b>1</b>" in html
    assert "resumes ready" in html


def test_job_detail_lists_generated_documents() -> None:
    """Every stored version of a resume is shown, newest first."""
    from pathlib import Path

    from omen_jobs.models.document import Document, DocumentType

    job = make_job()
    job.id = 3
    docs = [
        Document(
            job_id=3,
            document_type=DocumentType.RESUME,
            version=v,
            path=Path(f"data/generated/resume-acme-pm-v{v}.pdf"),
        )
        for v in (2, 1)
    ]
    html = render.job_detail(job, make_analysis(3), docs)

    assert "Tailored resumes" in html
    assert "resume-acme-pm-v2.pdf" in html
    assert "resume-acme-pm-v1.pdf" in html
    # The files do not exist in a test tree, which the page states rather
    # than linking to something that will 404.
    assert "file missing" in html


def test_job_detail_shows_full_reasoning() -> None:
    """The detail page surfaces every part of the analysis."""
    job = make_job()
    job.id = 3
    html = render.job_detail(job, make_analysis(3))

    assert "Deep product experience" in html
    assert "No payments background" in html
    assert "PCI DSS" in html
    assert "Good fit overall." in html
    assert "gpt-4o-mini" in html


def test_job_detail_without_analysis_prompts_for_one() -> None:
    """An unscored job explains how to score it."""
    job = make_job()
    job.id = 3
    assert "omen analyze" in render.job_detail(job, None)


def test_rendering_escapes_user_content() -> None:
    """Job text is escaped; a posting cannot inject markup into the page."""
    job = make_job(title="<script>alert('xss')</script> Manager")
    job.id = 1
    html = render.job_detail(job, None)
    assert "<script>alert" not in html
    assert "&lt;script&gt;" in html


# --- Row collection -------------------------------------------------------


def test_collect_rows_sorts_scored_jobs_first(uow: UnitOfWork) -> None:
    """Scored jobs lead, best first; unscored sink to the bottom."""
    low = uow.jobs.upsert(make_job("low"))
    high = uow.jobs.upsert(make_job("high"))
    unscored = uow.jobs.upsert(make_job("none"))
    assert low.id and high.id
    uow.analyses.create(make_analysis(low.id, 55))
    uow.analyses.create(make_analysis(high.id, 91))

    rows = collect_rows(uow)
    assert [job.external_id for job, _ in rows] == ["high", "low", "none"]
    assert rows[2][1] is None
    assert unscored.id is not None


def test_collect_rows_deduplicates(uow: UnitOfWork) -> None:
    """A job is listed once even though every status is queried."""
    stored = uow.jobs.upsert(make_job())
    assert stored.id is not None
    assert len(collect_rows(uow)) == 1


# --- Analysis orchestration ----------------------------------------------


class StubAnalyzer:
    """Returns a fixed analysis for every job, recording what it saw."""

    def __init__(self, score: float = 78.0) -> None:
        self._score = score
        self.seen: list[Job] = []
        self.closed = False

    async def close(self) -> None:
        self.closed = True

    async def analyze_many(self, jobs: list[Job]) -> list[tuple[Job, JobAnalysis | None]]:
        self.seen.extend(jobs)
        results = []
        for job in jobs:
            analysis = make_analysis(job.id or 0, self._score)
            # The real analyzer always stamps this; without it every
            # stored analysis would look stale and be re-scored forever.
            analysis.source_content_hash = job.content_hash or job.compute_content_hash()
            results.append((job, analysis))
        return results


async def test_analysis_persists_and_promotes_passing_jobs(uow: UnitOfWork) -> None:
    """A job clearing the threshold is queued for application."""
    stored = uow.jobs.upsert(make_job())
    service = AnalysisService(uow, StubAnalyzer(88), threshold=70)  # type: ignore[arg-type]
    report = await service.run()

    assert report.total_analysed == 1
    assert stored.id is not None
    refreshed = uow.jobs.get(stored.id)
    assert refreshed is not None
    assert refreshed.status is JobStatus.QUEUED
    assert refreshed.ai_score == 88


async def test_analysis_leaves_failing_jobs_analysed_not_queued(uow: UnitOfWork) -> None:
    """Below the threshold a job stays analysed so a later change can promote it."""
    stored = uow.jobs.upsert(make_job())
    service = AnalysisService(uow, StubAnalyzer(40), threshold=70)  # type: ignore[arg-type]
    await service.run()

    assert stored.id is not None
    refreshed = uow.jobs.get(stored.id)
    assert refreshed is not None
    assert refreshed.status is JobStatus.ANALYZED


async def test_analysis_skips_jobs_already_scored(uow: UnitOfWork) -> None:
    """Re-running costs nothing when nothing has changed."""
    uow.jobs.upsert(make_job())
    analyzer = StubAnalyzer()
    service = AnalysisService(uow, analyzer, threshold=70)  # type: ignore[arg-type]

    await service.run()
    first_count = len(analyzer.seen)
    await service.run()

    assert first_count == 1
    assert len(analyzer.seen) == 1, "a second run must not re-analyse"


async def test_force_reanalyses_everything(uow: UnitOfWork) -> None:
    """--force re-scores even current analyses."""
    uow.jobs.upsert(make_job())
    analyzer = StubAnalyzer()
    service = AnalysisService(uow, analyzer, threshold=70)  # type: ignore[arg-type]

    await service.run()
    await service.run(force=True)
    assert len(analyzer.seen) == 2


async def test_an_edited_posting_is_rescored(uow: UnitOfWork) -> None:
    """A changed description invalidates the stored score.

    Trusting a score computed from a description the company has since
    rewritten is worse than paying to score it again.
    """
    stored = uow.jobs.upsert(make_job())
    analyzer = StubAnalyzer()
    service = AnalysisService(uow, analyzer, threshold=70)  # type: ignore[arg-type]
    await service.run()

    assert stored.id is not None
    edited = uow.jobs.get(stored.id)
    assert edited is not None
    edited.description = "Completely rewritten posting. " * 12
    edited.content_hash = edited.compute_content_hash()
    uow.jobs.upsert(edited)

    await service.run()
    assert len(analyzer.seen) == 2


async def test_jobs_without_descriptions_are_not_analysed(uow: UnitOfWork) -> None:
    """Nothing is paid for on a job there is nothing to read."""
    thin = make_job()
    thin.description = "too short"
    thin.status = JobStatus.DISCOVERED
    uow.jobs.upsert(thin)

    analyzer = StubAnalyzer()
    await AnalysisService(uow, analyzer, threshold=70).run()  # type: ignore[arg-type]
    assert analyzer.seen == []


@pytest.mark.parametrize(
    ("score", "expected"),
    [(95, True), (70, True), (69.9, False), (0, False)],
)
def test_threshold_boundary(score: float, expected: bool) -> None:
    """The threshold is inclusive at the boundary."""
    analysis = make_analysis(1, score)
    assert analysis.is_recommended(70) is expected


def test_a_skip_verdict_never_qualifies() -> None:
    """An explicit skip overrides a passing score."""
    analysis = make_analysis(1, 95)
    analysis.recommendation = Recommendation.SKIP
    assert not analysis.is_recommended(70)


def test_stats_placeholder_is_unused(uow: UnitOfWork) -> None:
    """Guard that the fake stats object still matches what render reads."""
    html = render.dashboard(stats=FakeStats(), rows=[], threshold=70, analysed_count=0)
    assert "0/10" in html


def test_server_answers_post_to_api_answer():
    """The extension POSTs here; a missing do_POST returns 501 silently.

    This method was lost once during an unrelated edit, and the only
    symptom was the extension reporting it could not reach a server that
    was running. A direct check is cheap insurance against a repeat.
    """
    from omen_jobs.web.server import _Handler

    assert hasattr(_Handler, "do_POST"), "do_POST is missing - the extension will 501"
