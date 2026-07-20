"""Exception hierarchy for OMEN Jobs.

A single root (:class:`OmenError`) lets the CLI present clean, actionable
messages while still allowing precise ``except`` clauses internally.

The most important member is :class:`InterventionRequired`. It is not a
failure - it is a deliberate, structured hand-off to the user whenever the
automation cannot proceed with confidence (CAPTCHA, MFA, an unrecognised
form field, a validation error). Raising it always halts the workflow and
preserves state rather than guessing.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any


class OmenError(Exception):
    """Base class for every error raised by this application.

    Args:
        message: Human-readable description of what went wrong.
        context: Structured detail attached to logs and the errors table.
    """

    def __init__(self, message: str, /, **context: Any) -> None:
        super().__init__(message)
        self.message = message
        self.context: dict[str, Any] = context

    def __str__(self) -> str:
        if not self.context:
            return self.message
        detail = ", ".join(f"{k}={v!r}" for k, v in sorted(self.context.items()))
        return f"{self.message} ({detail})"


class ConfigurationError(OmenError):
    """Configuration or user profile is missing, malformed, or inconsistent."""


class StorageError(OmenError):
    """A database operation failed or violated an invariant."""


class BrowserError(OmenError):
    """A browser-level operation failed after exhausting its retries."""


class SiteError(OmenError):
    """A site plugin could not complete an operation.

    Args:
        message: Human-readable description.
        site: Slug of the site plugin that raised the error.
        context: Additional structured detail.
    """

    def __init__(self, message: str, /, *, site: str, **context: Any) -> None:
        super().__init__(message, site=site, **context)
        self.site = site


class AIError(OmenError):
    """The AI provider was unreachable, timed out, or returned unusable output."""


class InterventionReason(StrEnum):
    """Why automation stopped and handed control back to the user."""

    CAPTCHA = "captcha"
    MFA = "mfa"
    LOGIN_REQUIRED = "login_required"
    UNKNOWN_FIELD = "unknown_field"
    UNEXPECTED_LAYOUT = "unexpected_layout"
    VALIDATION_ERROR = "validation_error"
    RATE_LIMITED = "rate_limited"
    LOW_CONFIDENCE = "low_confidence"
    DAILY_LIMIT_REACHED = "daily_limit_reached"


class InterventionRequired(OmenError):
    """Automation paused because it cannot safely continue on its own.

    This is raised rather than guessing. Callers are expected to persist
    state, capture a screenshot, explain the situation, and wait for the
    user to resolve it or choose how to proceed.

    Args:
        message: Explanation shown directly to the user.
        reason: Machine-readable category driving the CLI's prompt.
        recoverable: Whether the workflow can resume after user action.
        context: Additional structured detail (URL, field name, ...).
    """

    def __init__(
        self,
        message: str,
        /,
        *,
        reason: InterventionReason,
        recoverable: bool = True,
        **context: Any,
    ) -> None:
        super().__init__(message, reason=reason.value, **context)
        self.reason = reason
        self.recoverable = recoverable


__all__ = [
    "AIError",
    "BrowserError",
    "ConfigurationError",
    "InterventionReason",
    "InterventionRequired",
    "OmenError",
    "SiteError",
    "StorageError",
]
