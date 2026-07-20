"""Persistence for the audit trail: activity logs and captured errors."""

from __future__ import annotations

import sqlite3
import traceback as tb_module

from omen_jobs.core.clock import isoformat, parse_datetime
from omen_jobs.models.records import ActivityLog, ErrorRecord
from omen_jobs.storage.repositories.base import BaseRepository

_ACTIVITY_COLUMNS = (
    "id, job_id, application_id, site, action, detail, level, context, created_at"
)
_ERROR_COLUMNS = (
    "id, job_id, application_id, site, error_type, message, traceback, "
    "screenshot_path, url, context, resolved, created_at"
)


class ActivityRepository(BaseRepository):
    """Append-only record of actions taken during a run."""

    def record(self, entry: ActivityLog) -> ActivityLog:
        """Persist an activity entry.

        Args:
            entry: The activity to record.

        Returns:
            The entry with ``id`` populated.
        """
        cursor = self._execute(
            """
            INSERT INTO activity_logs (
                job_id, application_id, site, action, detail, level,
                context, created_at
            ) VALUES (?,?,?,?,?,?,?,?)
            """,
            (
                entry.job_id,
                entry.application_id,
                entry.site,
                entry.action,
                entry.detail,
                entry.level,
                self.dump_json(entry.context),
                isoformat(entry.created_at),
            ),
        )
        entry.id = int(cursor.lastrowid or 0)
        return entry

    def list_for_application(
        self, application_id: int, *, limit: int = 200
    ) -> list[ActivityLog]:
        """Return the activity trail for one application, newest first."""
        rows = self._fetch_all(
            f"SELECT {_ACTIVITY_COLUMNS} FROM activity_logs "
            "WHERE application_id = ? ORDER BY created_at DESC, id DESC LIMIT ?",
            (application_id, limit),
        )
        return [self._to_model(row) for row in rows]

    def recent(self, *, limit: int = 50) -> list[ActivityLog]:
        """Return the most recent activity across the whole application."""
        rows = self._fetch_all(
            f"SELECT {_ACTIVITY_COLUMNS} FROM activity_logs "
            "ORDER BY created_at DESC, id DESC LIMIT ?",
            (limit,),
        )
        return [self._to_model(row) for row in rows]

    def _to_model(self, row: sqlite3.Row) -> ActivityLog:
        """Map a database row to an :class:`ActivityLog`."""
        return ActivityLog(
            id=row["id"],
            job_id=row["job_id"],
            application_id=row["application_id"],
            site=row["site"],
            action=row["action"],
            detail=row["detail"],
            level=row["level"],
            context=self.load_json(row["context"], {}),
            created_at=parse_datetime(row["created_at"]),
        )


class ErrorRepository(BaseRepository):
    """Captured failures, retained for post-run diagnosis."""

    def record(self, error: ErrorRecord) -> ErrorRecord:
        """Persist an error record.

        Args:
            error: The error to record.

        Returns:
            The record with ``id`` populated.
        """
        cursor = self._execute(
            """
            INSERT INTO errors (
                job_id, application_id, site, error_type, message, traceback,
                screenshot_path, url, context, resolved, created_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                error.job_id,
                error.application_id,
                error.site,
                error.error_type,
                error.message,
                error.traceback,
                error.screenshot_path,
                error.url,
                self.dump_json(error.context),
                int(error.resolved),
                isoformat(error.created_at),
            ),
        )
        error.id = int(cursor.lastrowid or 0)
        return error

    def record_exception(
        self,
        exc: BaseException,
        *,
        job_id: int | None = None,
        application_id: int | None = None,
        site: str | None = None,
        url: str | None = None,
        screenshot_path: str | None = None,
    ) -> ErrorRecord:
        """Capture a live exception, including its traceback.

        Args:
            exc: The exception being handled.
            job_id: Related job, if known.
            application_id: Related application, if known.
            site: Site plugin slug, if known.
            url: Page URL at the time of failure.
            screenshot_path: Path to a captured screenshot.

        Returns:
            The persisted :class:`ErrorRecord`.
        """
        context = dict(getattr(exc, "context", {}) or {})
        return self.record(
            ErrorRecord(
                job_id=job_id,
                application_id=application_id,
                site=site,
                error_type=type(exc).__name__,
                message=str(exc),
                traceback="".join(
                    tb_module.format_exception(type(exc), exc, exc.__traceback__)
                ),
                screenshot_path=screenshot_path,
                url=url,
                context=context,
            )
        )

    def list_unresolved(self, *, limit: int = 50) -> list[ErrorRecord]:
        """Return unresolved errors, newest first."""
        rows = self._fetch_all(
            f"SELECT {_ERROR_COLUMNS} FROM errors WHERE resolved = 0 "
            "ORDER BY created_at DESC, id DESC LIMIT ?",
            (limit,),
        )
        return [self._to_model(row) for row in rows]

    def mark_resolved(self, error_id: int) -> None:
        """Mark an error as handled so it stops surfacing in the dashboard."""
        self._execute("UPDATE errors SET resolved = 1 WHERE id = ?", (error_id,))

    def total_unresolved(self) -> int:
        """Return the count of unresolved errors."""
        return self._count("SELECT COUNT(*) FROM errors WHERE resolved = 0")

    def _to_model(self, row: sqlite3.Row) -> ErrorRecord:
        """Map a database row to an :class:`ErrorRecord`."""
        return ErrorRecord(
            id=row["id"],
            job_id=row["job_id"],
            application_id=row["application_id"],
            site=row["site"],
            error_type=row["error_type"],
            message=row["message"],
            traceback=row["traceback"],
            screenshot_path=row["screenshot_path"],
            url=row["url"],
            context=self.load_json(row["context"], {}),
            resolved=bool(row["resolved"]),
            created_at=parse_datetime(row["created_at"]),
        )


__all__ = ["ActivityRepository", "ErrorRepository"]
