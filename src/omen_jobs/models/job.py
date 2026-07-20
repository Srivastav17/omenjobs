"""The Job domain model."""

from __future__ import annotations

import hashlib
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

from omen_jobs.core.clock import utcnow


class WorkMode(StrEnum):
    """Where the work is performed."""

    REMOTE = "remote"
    HYBRID = "hybrid"
    ONSITE = "onsite"
    UNKNOWN = "unknown"


class JobStatus(StrEnum):
    """Lifecycle of a job posting inside OMEN.

    The progression is deliberately linear so an interrupted run can be
    resumed by querying for whatever stage it stopped at.
    """

    DISCOVERED = "discovered"      # found in search results, no description yet
    EXTRACTED = "extracted"        # full description fetched and stored
    ANALYZED = "analyzed"          # AI score and analysis attached
    QUEUED = "queued"              # passed the score threshold, ready to apply
    APPLIED = "applied"            # an application exists for it
    SKIPPED = "skipped"            # filtered out (blocked company, low score)
    FAILED = "failed"              # extraction or analysis failed terminally


class Job(BaseModel):
    """A single job posting collected from a site.

    ``site`` plus ``external_id`` form the natural key used for
    deduplication, so re-running a search never creates duplicate rows.
    """

    model_config = ConfigDict(str_strip_whitespace=True, validate_assignment=True)

    id: int | None = None
    site: str = Field(min_length=1, description="Site plugin slug, e.g. 'lever'.")
    external_id: str = Field(
        min_length=1, description="Site's own posting identifier, stable across runs."
    )
    title: str = Field(min_length=1)
    company: str = Field(min_length=1)
    location: str = ""
    url: str = Field(min_length=1)
    description: str = ""

    salary_min: float | None = None
    salary_max: float | None = None
    salary_currency: str | None = None
    salary_raw: str | None = None

    work_mode: WorkMode = WorkMode.UNKNOWN
    posted_at: datetime | None = None
    collected_at: datetime = Field(default_factory=utcnow)

    status: JobStatus = JobStatus.DISCOVERED
    ai_score: float | None = Field(default=None, ge=0, le=100)
    content_hash: str | None = None
    notes: str | None = None

    @field_validator("site", "external_id")
    @classmethod
    def _normalise_key_part(cls, value: str) -> str:
        """Lowercase natural-key components so dedup is case-insensitive."""
        return value.strip().lower()

    @property
    def dedup_key(self) -> tuple[str, str]:
        """Natural key used for upserts and duplicate detection."""
        return (self.site, self.external_id)

    def compute_content_hash(self) -> str:
        """Hash the fields that determine whether a posting changed.

        Used to detect edited descriptions so a stale AI analysis can be
        invalidated instead of silently reused.

        Returns:
            A hex SHA-256 digest.
        """
        payload = "\x1f".join(
            (self.title, self.company, self.location, self.description)
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def has_description(self) -> bool:
        """Whether a description substantial enough to analyse is present."""
        return len(self.description.strip()) >= 100


__all__ = ["Job", "JobStatus", "WorkMode"]
