"""Application persistence and the daily submission quota."""

from __future__ import annotations

import sqlite3
from datetime import date

from omen_jobs.core.clock import isoformat, parse_datetime, utcnow, utctoday
from omen_jobs.models.application import Application, ApplicationStatus, SubmitMode
from omen_jobs.storage.repositories.base import BaseRepository

_COLUMNS = (
    "id, job_id, status, submit_mode, resume_document_id, "
    "cover_letter_document_id, intervention_reason, intervention_message, "
    "last_screenshot, created_at, updated_at, submitted_at, notes"
)

# Statuses that consume the daily quota. Mirrors
# ApplicationStatus.counts_toward_daily_limit, expressed for SQL.
_QUOTA_STATUSES = (
    ApplicationStatus.SUBMITTED.value,
    ApplicationStatus.REJECTED.value,
    ApplicationStatus.INTERVIEW.value,
    ApplicationStatus.OFFER.value,
)


class ApplicationRepository(BaseRepository):
    """Reads and writes application attempts."""

    def create(self, application: Application) -> Application:
        """Insert a new application.

        Args:
            application: The application to persist.

        Returns:
            The application with ``id`` populated.
        """
        now = utcnow()
        application.created_at = now
        application.updated_at = now
        cursor = self._execute(
            """
            INSERT INTO applications (
                job_id, status, submit_mode, resume_document_id,
                cover_letter_document_id, intervention_reason,
                intervention_message, last_screenshot,
                created_at, updated_at, submitted_at, notes
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                application.job_id,
                application.status.value,
                application.submit_mode.value,
                application.resume_document_id,
                application.cover_letter_document_id,
                application.intervention_reason,
                application.intervention_message,
                application.last_screenshot,
                isoformat(application.created_at),
                isoformat(application.updated_at),
                isoformat(application.submitted_at)
                if application.submitted_at
                else None,
                application.notes,
            ),
        )
        application.id = int(cursor.lastrowid or 0)
        return application

    def update(self, application: Application) -> Application:
        """Persist changes to an existing application.

        Args:
            application: An application with a non-``None`` ``id``.

        Returns:
            The updated application, with ``updated_at`` refreshed.

        Raises:
            ValueError: If the application has no ``id``.
        """
        if application.id is None:
            raise ValueError("Cannot update an application without an id")
        application.updated_at = utcnow()
        self._execute(
            """
            UPDATE applications SET
                status = ?, submit_mode = ?, resume_document_id = ?,
                cover_letter_document_id = ?, intervention_reason = ?,
                intervention_message = ?, last_screenshot = ?,
                updated_at = ?, submitted_at = ?, notes = ?
            WHERE id = ?
            """,
            (
                application.status.value,
                application.submit_mode.value,
                application.resume_document_id,
                application.cover_letter_document_id,
                application.intervention_reason,
                application.intervention_message,
                application.last_screenshot,
                isoformat(application.updated_at),
                isoformat(application.submitted_at)
                if application.submitted_at
                else None,
                application.notes,
                application.id,
            ),
        )
        return application

    def get(self, application_id: int) -> Application | None:
        """Fetch an application by primary key, or ``None`` if absent."""
        row = self._fetch_one(
            f"SELECT {_COLUMNS} FROM applications WHERE id = ?", (application_id,)
        )
        return self._to_model(row) if row else None

    def get_for_job(self, job_id: int) -> Application | None:
        """Return the most recent application for a job, if any."""
        row = self._fetch_one(
            f"SELECT {_COLUMNS} FROM applications WHERE job_id = ? "
            "ORDER BY created_at DESC LIMIT 1",
            (job_id,),
        )
        return self._to_model(row) if row else None

    def list_by_status(
        self, status: ApplicationStatus, *, limit: int = 100
    ) -> list[Application]:
        """Return applications in a given status, newest first."""
        rows = self._fetch_all(
            f"SELECT {_COLUMNS} FROM applications WHERE status = ? "
            "ORDER BY updated_at DESC LIMIT ?",
            (status.value, limit),
        )
        return [self._to_model(row) for row in rows]

    def list_needing_user(self, *, limit: int = 100) -> list[Application]:
        """Return applications paused awaiting the user.

        This is what ``omen resume`` reads to pick work back up after an
        interruption.

        Args:
            limit: Maximum rows to return.

        Returns:
            Applications awaiting review or intervention.
        """
        rows = self._fetch_all(
            f"SELECT {_COLUMNS} FROM applications WHERE status IN (?, ?) "
            "ORDER BY updated_at ASC LIMIT ?",
            (
                ApplicationStatus.NEEDS_INTERVENTION.value,
                ApplicationStatus.AWAITING_REVIEW.value,
                limit,
            ),
        )
        return [self._to_model(row) for row in rows]

    def count_submitted_on(self, day: date | None = None) -> int:
        """Count submissions on a given UTC day, for quota enforcement.

        Args:
            day: The UTC date to count. Defaults to today.

        Returns:
            Number of applications that consumed quota that day.
        """
        target = (day or utctoday()).isoformat()
        placeholders = ",".join("?" * len(_QUOTA_STATUSES))
        return self._count(
            "SELECT COUNT(*) FROM applications "
            f"WHERE status IN ({placeholders}) "
            "AND submitted_at IS NOT NULL AND substr(submitted_at, 1, 10) = ?",
            (*_QUOTA_STATUSES, target),
        )

    def count_by_status(self) -> dict[str, int]:
        """Return a status -> count mapping for the dashboard."""
        rows = self._fetch_all(
            "SELECT status, COUNT(*) AS n FROM applications GROUP BY status"
        )
        return {row["status"]: int(row["n"]) for row in rows}

    def total(self) -> int:
        """Return the total number of applications recorded."""
        return self._count("SELECT COUNT(*) FROM applications")

    @staticmethod
    def _to_model(row: sqlite3.Row) -> Application:
        """Map a database row to an :class:`Application`."""
        return Application(
            id=row["id"],
            job_id=row["job_id"],
            status=ApplicationStatus(row["status"]),
            submit_mode=SubmitMode(row["submit_mode"]),
            resume_document_id=row["resume_document_id"],
            cover_letter_document_id=row["cover_letter_document_id"],
            intervention_reason=row["intervention_reason"],
            intervention_message=row["intervention_message"],
            last_screenshot=row["last_screenshot"],
            created_at=parse_datetime(row["created_at"]),
            updated_at=parse_datetime(row["updated_at"]),
            submitted_at=parse_datetime(row["submitted_at"]),
            notes=row["notes"],
        )


__all__ = ["ApplicationRepository"]
