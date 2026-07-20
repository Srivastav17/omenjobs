"""The Application domain model - one attempt to apply to one job."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from omen_jobs.core.clock import utcnow


class SubmitMode(StrEnum):
    """How far automation is permitted to go on a given site."""

    ASSISTED = "assisted"
    """Fill the form, then hand the browser to the user to submit."""

    AUTO_AFTER_REVIEW = "auto_after_review"
    """Fill the form, show a preview, submit only on explicit approval."""


class ApplicationStatus(StrEnum):
    """Lifecycle of an application.

    ``NEEDS_INTERVENTION`` is a first-class state, not an error: it means
    the run stopped safely and is waiting on the user, and it is what
    ``omen resume`` looks for.
    """

    DRAFT = "draft"                          # documents generated, not opened yet
    FORM_FILLED = "form_filled"              # fields populated, awaiting review
    AWAITING_REVIEW = "awaiting_review"      # preview shown, awaiting approval
    NEEDS_INTERVENTION = "needs_intervention"  # paused: CAPTCHA, MFA, unknown field
    SUBMITTED = "submitted"
    REJECTED = "rejected"
    INTERVIEW = "interview"
    OFFER = "offer"
    WITHDRAWN = "withdrawn"
    FAILED = "failed"

    @property
    def is_terminal(self) -> bool:
        """Whether no further automated action will be taken."""
        return self in {
            ApplicationStatus.REJECTED,
            ApplicationStatus.OFFER,
            ApplicationStatus.WITHDRAWN,
            ApplicationStatus.FAILED,
        }

    @property
    def counts_toward_daily_limit(self) -> bool:
        """Whether this application consumes today's submission quota."""
        return self in {
            ApplicationStatus.SUBMITTED,
            ApplicationStatus.REJECTED,
            ApplicationStatus.INTERVIEW,
            ApplicationStatus.OFFER,
        }


class Application(BaseModel):
    """A tracked application attempt against a single job."""

    model_config = ConfigDict(str_strip_whitespace=True, validate_assignment=True)

    id: int | None = None
    job_id: int
    status: ApplicationStatus = ApplicationStatus.DRAFT
    submit_mode: SubmitMode = SubmitMode.AUTO_AFTER_REVIEW

    resume_document_id: int | None = None
    cover_letter_document_id: int | None = None

    # Set when status is NEEDS_INTERVENTION, so the CLI can explain why.
    intervention_reason: str | None = None
    intervention_message: str | None = None
    last_screenshot: str | None = None

    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    submitted_at: datetime | None = None
    notes: str | None = None

    def needs_user(self) -> bool:
        """Whether this application is blocked waiting on the user."""
        return self.status in {
            ApplicationStatus.NEEDS_INTERVENTION,
            ApplicationStatus.AWAITING_REVIEW,
        }


__all__ = ["Application", "ApplicationStatus", "SubmitMode"]
