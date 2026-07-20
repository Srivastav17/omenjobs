"""Tests for domain model behaviour."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from omen_jobs.config.profile import UserProfile
from omen_jobs.models.analysis import JobAnalysis, Recommendation
from omen_jobs.models.application import ApplicationStatus
from omen_jobs.models.job import Job


class TestJob:
    """Job model invariants."""

    def test_natural_key_is_normalised(self) -> None:
        """Site and external id are lowercased for stable dedup."""
        job = Job(
            site="  LeVeR ",
            external_id=" ABC-123 ",
            title="Engineer",
            company="Acme",
            url="https://example.com",
        )
        assert job.dedup_key == ("lever", "abc-123")

    def test_content_hash_tracks_meaningful_changes(self, sample_job: Job) -> None:
        """The hash changes when the description does, and not otherwise."""
        original = sample_job.compute_content_hash()
        sample_job.notes = "irrelevant to matching"
        assert sample_job.compute_content_hash() == original

        sample_job.description = "Something entirely different."
        assert sample_job.compute_content_hash() != original

    def test_has_description_rejects_stubs(self, sample_job: Job) -> None:
        """A search-result stub is not treated as analysable."""
        sample_job.description = "Apply now"
        assert not sample_job.has_description()

    def test_score_must_be_within_range(self, sample_job: Job) -> None:
        """Scores outside 0-100 are rejected."""
        with pytest.raises(ValidationError):
            sample_job.ai_score = 101


class TestApplicationStatus:
    """Status classification used by the quota and the dashboard."""

    @pytest.mark.parametrize(
        ("status", "terminal"),
        [
            (ApplicationStatus.OFFER, True),
            (ApplicationStatus.REJECTED, True),
            (ApplicationStatus.DRAFT, False),
            (ApplicationStatus.NEEDS_INTERVENTION, False),
        ],
    )
    def test_terminal_classification(
        self, status: ApplicationStatus, terminal: bool
    ) -> None:
        """Terminal statuses stop further automated action."""
        assert status.is_terminal is terminal

    def test_drafts_do_not_consume_quota(self) -> None:
        """Only genuinely submitted applications count against the daily cap."""
        assert not ApplicationStatus.DRAFT.counts_toward_daily_limit
        assert not ApplicationStatus.AWAITING_REVIEW.counts_toward_daily_limit
        assert ApplicationStatus.SUBMITTED.counts_toward_daily_limit


class TestJobAnalysis:
    """Recommendation thresholds."""

    def test_skip_is_never_recommended_regardless_of_score(self) -> None:
        """An explicit SKIP overrides a passing numeric score."""
        analysis = JobAnalysis(score=95, recommendation=Recommendation.SKIP)
        assert not analysis.is_recommended(threshold=70)

    def test_score_must_clear_the_threshold(self) -> None:
        """Scores below the configured floor are not recommended."""
        analysis = JobAnalysis(score=65, recommendation=Recommendation.APPLY)
        assert not analysis.is_recommended(threshold=70)
        assert analysis.is_recommended(threshold=60)


class TestUserProfile:
    """Profile normalisation and fact extraction."""

    def test_skills_are_deduplicated_case_insensitively(
        self, sample_profile: UserProfile
    ) -> None:
        """Duplicate skills differing only in case collapse to one."""
        assert sample_profile.skills == ["Python", "SQL"]

    def test_name_splitting(self, sample_profile: UserProfile) -> None:
        """Forms that split the name field get sensible values."""
        assert sample_profile.personal.first_name == "Test"
        assert sample_profile.personal.last_name == "User"

    def test_known_facts_bound_the_resume_optimizer(
        self, sample_profile: UserProfile
    ) -> None:
        """Facts exposed to the optimizer come only from the profile."""
        facts = sample_profile.known_facts()
        assert facts["companies"] == ["Acme"]
        assert "Built a thing" in facts["highlights"]
        assert facts["years_of_experience"] == 3

    def test_missing_required_personal_fields_are_rejected(self) -> None:
        """A profile without a name cannot be constructed."""
        with pytest.raises(ValidationError):
            UserProfile.model_validate({"personal": {"email": "a@b.com"}})
