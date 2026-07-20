"""Audit records: activity log entries and captured errors.

These persist alongside the JSONL log file. The file is for grepping a run;
these tables are for joining audit history to a specific job or application
("show me everything that happened to application 41").
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from omen_jobs.core.clock import utcnow


class ActivityLog(BaseModel):
    """A single recorded action, typically a browser or AI operation."""

    model_config = ConfigDict(validate_assignment=True)

    id: int | None = None
    job_id: int | None = None
    application_id: int | None = None
    site: str | None = None
    action: str = Field(min_length=1, description="e.g. 'browser.click'.")
    detail: str = ""
    level: str = "info"
    context: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utcnow)


class ErrorRecord(BaseModel):
    """A captured failure, with enough state to diagnose it after the run."""

    model_config = ConfigDict(validate_assignment=True)

    id: int | None = None
    job_id: int | None = None
    application_id: int | None = None
    site: str | None = None
    error_type: str = Field(min_length=1, description="Exception class name.")
    message: str = ""
    traceback: str | None = None
    screenshot_path: str | None = None
    url: str | None = None
    context: dict[str, Any] = Field(default_factory=dict)
    resolved: bool = False
    created_at: datetime = Field(default_factory=utcnow)


__all__ = ["ActivityLog", "ErrorRecord"]
