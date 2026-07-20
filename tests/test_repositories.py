"""Tests for repository behaviour, focused on the non-obvious invariants."""

from __future__ import annotations

from datetime import timedelta

from omen_jobs.core.clock import utcnow
from omen_jobs.models.analysis import JobAnalysis, Recommendation
from omen_jobs.models.application import Application, ApplicationStatus
from omen_jobs.models.document import Document, DocumentType
from omen_jobs.models.job import Job, JobStatus
from omen_jobs.storage.unit_of_work import UnitOfWork


class TestJobRepository:
    """Job persistence and deduplication."""

    def test_upsert_assigns_id_and_hash(self, uow: UnitOfWork, sample_job: Job) -> None:
        """A new job gets a primary key and a content hash."""
        saved = uow.jobs.upsert(sample_job)
        assert saved.id is not None
        assert saved.content_hash

    def test_upsert_deduplicates_on_natural_key(
        self, uow: UnitOfWork, sample_job: Job
    ) -> None:
        """Re-collecting the same posting updates rather than duplicates."""
        first = uow.jobs.upsert(sample_job)
        again = uow.jobs.upsert(sample_job.model_copy(update={"id": None}))
        assert first.id == again.id
        assert uow.jobs.total() == 1

    def test_upsert_preserves_local_state(
        self, uow: UnitOfWork, sample_job: Job
    ) -> None:
        """A re-scrape must not discard an existing score or status."""
        saved = uow.jobs.upsert(sample_job)
        assert saved.id is not None
        uow.jobs.set_score(saved.id, 88.0)

        rescraped = sample_job.model_copy(
            update={"id": None, "status": JobStatus.DISCOVERED, "ai_score": None}
        )
        uow.jobs.upsert(rescraped)

        reloaded = uow.jobs.get(saved.id)
        assert reloaded is not None
        assert reloaded.ai_score == 88.0
        assert reloaded.status is JobStatus.ANALYZED

    def test_upsert_keeps_description_when_new_one_is_empty(
        self, uow: UnitOfWork, sample_job: Job
    ) -> None:
        """A search-result upsert must not wipe an extracted description."""
        saved = uow.jobs.upsert(sample_job)
        assert saved.id is not None

        stub = sample_job.model_copy(update={"id": None, "description": ""})
        uow.jobs.upsert(stub)

        reloaded = uow.jobs.get(saved.id)
        assert reloaded is not None
        assert reloaded.has_description()

    def test_natural_key_is_case_insensitive(self, uow: UnitOfWork, sample_job: Job) -> None:
        """Site and external id are normalised, so casing cannot duplicate."""
        uow.jobs.upsert(sample_job)
        variant = sample_job.model_copy(
            update={"id": None, "site": "LEVER", "external_id": "ABC-123"}
        )
        uow.jobs.upsert(variant)
        assert uow.jobs.total() == 1

    def test_list_top_scoring_orders_by_score(self, uow: UnitOfWork) -> None:
        """Top-scoring jobs come back highest first and respect the floor."""
        for index, score in enumerate((45.0, 92.0, 71.0)):
            job = uow.jobs.upsert(
                Job(
                    site="lever",
                    external_id=f"job-{index}",
                    title="Engineer",
                    company="Acme",
                    url=f"https://example.com/{index}",
                )
            )
            assert job.id is not None
            uow.jobs.set_score(job.id, score)

        top = uow.jobs.list_top_scoring(min_score=70)
        assert [j.ai_score for j in top] == [92.0, 71.0]


class TestApplicationRepository:
    """Application lifecycle and quota counting."""

    def test_daily_quota_counts_only_submitted_today(
        self, uow: UnitOfWork, sample_job: Job
    ) -> None:
        """Drafts and yesterday's submissions do not consume today's quota."""
        job = uow.jobs.upsert(sample_job)
        assert job.id is not None
        now = utcnow()

        uow.applications.create(Application(job_id=job.id))  # draft, no quota
        uow.applications.create(
            Application(
                job_id=job.id,
                status=ApplicationStatus.SUBMITTED,
                submitted_at=now,
            )
        )
        uow.applications.create(
            Application(
                job_id=job.id,
                status=ApplicationStatus.SUBMITTED,
                submitted_at=now - timedelta(days=1),
            )
        )

        assert uow.applications.count_submitted_on() == 1

    def test_list_needing_user_finds_paused_work(
        self, uow: UnitOfWork, sample_job: Job
    ) -> None:
        """Paused applications are discoverable for resumption."""
        job = uow.jobs.upsert(sample_job)
        assert job.id is not None
        uow.applications.create(Application(job_id=job.id))
        uow.applications.create(
            Application(
                job_id=job.id,
                status=ApplicationStatus.NEEDS_INTERVENTION,
                intervention_reason="captcha",
            )
        )

        pending = uow.applications.list_needing_user()
        assert len(pending) == 1
        assert pending[0].needs_user()

    def test_update_round_trips(self, uow: UnitOfWork, sample_job: Job) -> None:
        """Status changes persist and are readable back."""
        job = uow.jobs.upsert(sample_job)
        assert job.id is not None
        application = uow.applications.create(Application(job_id=job.id))
        application.status = ApplicationStatus.SUBMITTED
        application.submitted_at = utcnow()
        uow.applications.update(application)

        assert application.id is not None
        reloaded = uow.applications.get(application.id)
        assert reloaded is not None
        assert reloaded.status is ApplicationStatus.SUBMITTED
        assert reloaded.submitted_at is not None


class TestDocumentRepository:
    """Document versioning."""

    def test_versions_increment_per_job_and_type(
        self, uow: UnitOfWork, sample_job: Job, tmp_path
    ) -> None:
        """Regenerating a document creates a new version, never overwrites."""
        job = uow.jobs.upsert(sample_job)
        assert job.id is not None

        first = uow.documents.create(
            Document(
                job_id=job.id,
                document_type=DocumentType.RESUME,
                path=tmp_path / "resume-v1.md",
            )
        )
        second = uow.documents.create(
            Document(
                job_id=job.id,
                document_type=DocumentType.RESUME,
                path=tmp_path / "resume-v2.md",
            )
        )
        cover = uow.documents.create(
            Document(
                job_id=job.id,
                document_type=DocumentType.COVER_LETTER,
                path=tmp_path / "cover-v1.md",
            )
        )

        assert (first.version, second.version, cover.version) == (1, 2, 1)
        latest = uow.documents.latest_for_job(job.id, DocumentType.RESUME)
        assert latest is not None
        assert latest.version == 2


class TestAnalysisRepository:
    """Analysis staleness detection."""

    def test_analysis_is_stale_when_job_content_changes(
        self, uow: UnitOfWork, sample_job: Job
    ) -> None:
        """An edited posting invalidates its previous analysis."""
        job = uow.jobs.upsert(sample_job)
        assert job.id is not None and job.content_hash is not None

        uow.analyses.create(
            JobAnalysis(
                job_id=job.id,
                score=80,
                recommendation=Recommendation.APPLY,
                source_content_hash=job.content_hash,
            )
        )
        assert not uow.analyses.is_stale(job.id, job.content_hash)

        edited = sample_job.model_copy(
            update={"id": None, "description": "Completely rewritten description. " * 10}
        )
        updated = uow.jobs.upsert(edited)
        assert updated.content_hash is not None
        assert uow.analyses.is_stale(job.id, updated.content_hash)

    def test_average_score_uses_latest_analysis_per_job(
        self, uow: UnitOfWork, sample_job: Job
    ) -> None:
        """Re-analysis replaces, rather than skews, the average."""
        job = uow.jobs.upsert(sample_job)
        assert job.id is not None
        for score in (10.0, 90.0):
            uow.analyses.create(
                JobAnalysis(
                    job_id=job.id, score=score, recommendation=Recommendation.APPLY
                )
            )
        assert uow.analyses.average_score() == 90.0


class TestErrorRepository:
    """Error capture."""

    def test_record_exception_captures_traceback_and_context(
        self, uow: UnitOfWork
    ) -> None:
        """A live exception is stored with its traceback and structured context."""
        from omen_jobs.core.exceptions import SiteError

        try:
            raise SiteError("Login failed", site="lever", attempt=2)
        except SiteError as exc:
            record = uow.errors.record_exception(exc, site="lever")

        assert record.id is not None
        assert record.error_type == "SiteError"
        assert record.traceback and "SiteError" in record.traceback
        assert record.context["attempt"] == 2
        assert uow.errors.total_unresolved() == 1

        uow.errors.mark_resolved(record.id)
        assert uow.errors.total_unresolved() == 0
