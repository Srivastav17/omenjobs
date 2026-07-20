"""AI job-match analysis model.

This doubles as the JSON schema handed to Ollama's structured-output mode.
Constraining a small local model to a schema is far more reliable than
asking it for free-form text and parsing afterwards.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from omen_jobs.core.clock import utcnow


class Recommendation(StrEnum):
    """The assistant's suggested course of action for a job."""

    STRONG_APPLY = "strong_apply"
    APPLY = "apply"
    STRETCH = "stretch"      # worth a shot, notable gaps
    SKIP = "skip"


class JobAnalysis(BaseModel):
    """Structured comparison of the user's resume against a job description."""

    model_config = ConfigDict(str_strip_whitespace=True, validate_assignment=True)

    id: int | None = None
    job_id: int | None = None

    score: float = Field(
        ge=0, le=100, description="Overall match score, 0-100."
    )
    recommendation: Recommendation
    summary: str = Field(default="", description="One-paragraph rationale.")
    strengths: list[str] = Field(default_factory=list)
    weaknesses: list[str] = Field(default_factory=list)
    missing_skills: list[str] = Field(default_factory=list)
    matched_keywords: list[str] = Field(default_factory=list)

    model_name: str = Field(default="", description="Model that produced this.")
    # Hash of the job content analysed, so an edited posting invalidates it.
    source_content_hash: str | None = None
    created_at: datetime = Field(default_factory=utcnow)

    def is_recommended(self, threshold: float) -> bool:
        """Whether this job clears the configured application threshold.

        Args:
            threshold: Minimum acceptable score from configuration.

        Returns:
            ``True`` if the job should be queued for application.
        """
        return self.score >= threshold and self.recommendation is not Recommendation.SKIP


__all__ = ["JobAnalysis", "Recommendation"]
