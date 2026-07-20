"""Tests for connection handling and migrations."""

from __future__ import annotations

import sqlite3

import pytest

from omen_jobs.core.exceptions import StorageError
from omen_jobs.storage.database import Database


def test_migrations_create_expected_tables(database: Database) -> None:
    """All domain tables exist after migration."""
    tables = set(database.table_names())
    assert {
        "jobs",
        "job_analyses",
        "documents",
        "applications",
        "activity_logs",
        "errors",
        "schema_migrations",
    } <= tables


def test_migrations_are_idempotent(database: Database) -> None:
    """Re-running migrate applies nothing the second time."""
    assert database.migrate() == []
    assert database.applied_migrations() == ["001_initial.sql"]


def test_foreign_keys_are_enforced(database: Database) -> None:
    """A child row referencing a missing job is rejected by SQLite itself."""
    with pytest.raises(sqlite3.IntegrityError):
        database.connect().execute(
            "INSERT INTO applications (job_id, created_at, updated_at) "
            "VALUES (9999, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')"
        )


def test_repository_wraps_integrity_errors(database: Database) -> None:
    """Going through a repository surfaces a domain error, not a driver error."""
    from omen_jobs.models.application import Application
    from omen_jobs.storage.repositories import ApplicationRepository

    with pytest.raises(StorageError):
        ApplicationRepository(database).create(Application(job_id=9999))


def test_transaction_rolls_back_on_error(database: Database) -> None:
    """A failed transaction leaves no partial writes behind."""
    with pytest.raises(RuntimeError):
        with database.transaction() as conn:
            conn.execute(
                "INSERT INTO jobs (site, external_id, title, company, url, collected_at) "
                "VALUES ('lever', 'x', 't', 'c', 'u', '2026-01-01T00:00:00+00:00')"
            )
            raise RuntimeError("boom")

    count = database.connect().execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    assert count == 0


def test_cascade_delete_removes_children(database: Database) -> None:
    """Deleting a job removes its dependent rows."""
    conn = database.connect()
    conn.execute(
        "INSERT INTO jobs (site, external_id, title, company, url, collected_at) "
        "VALUES ('lever', 'x', 't', 'c', 'u', '2026-01-01T00:00:00+00:00')"
    )
    job_id = conn.execute("SELECT id FROM jobs").fetchone()[0]
    conn.execute(
        "INSERT INTO applications (job_id, created_at, updated_at) VALUES (?, ?, ?)",
        (job_id, "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"),
    )

    conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
    remaining = conn.execute("SELECT COUNT(*) FROM applications").fetchone()[0]
    assert remaining == 0
