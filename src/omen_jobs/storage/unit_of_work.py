"""Unit of Work: a single injectable handle onto all repositories.

Rather than threading six repository instances through every service, the
rest of the application depends on this one object. It is the dependency
injection seam: production wires it to a real SQLite file, tests wire it to
``:memory:``, and no calling code changes.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from functools import cached_property
from pathlib import Path

from omen_jobs.storage.database import Database
from omen_jobs.storage.repositories import (
    ActivityRepository,
    AnalysisRepository,
    ApplicationRepository,
    DocumentRepository,
    ErrorRepository,
    JobRepository,
)


class UnitOfWork:
    """Aggregates repositories over one database connection.

    Args:
        database: The database to operate on.
    """

    def __init__(self, database: Database) -> None:
        self._db = database

    @classmethod
    def from_path(cls, path: Path | str, *, migrate: bool = True) -> UnitOfWork:
        """Build a unit of work from a database path.

        Args:
            path: Database file location, or ``":memory:"``.
            migrate: Whether to apply pending migrations immediately.

        Returns:
            A ready-to-use :class:`UnitOfWork`.
        """
        database = Database(path)
        database.connect()
        if migrate:
            database.migrate()
        return cls(database)

    @property
    def database(self) -> Database:
        """The underlying database handle."""
        return self._db

    @cached_property
    def jobs(self) -> JobRepository:
        """Repository for job postings."""
        return JobRepository(self._db)

    @cached_property
    def applications(self) -> ApplicationRepository:
        """Repository for application attempts."""
        return ApplicationRepository(self._db)

    @cached_property
    def documents(self) -> DocumentRepository:
        """Repository for generated documents."""
        return DocumentRepository(self._db)

    @cached_property
    def analyses(self) -> AnalysisRepository:
        """Repository for AI match analyses."""
        return AnalysisRepository(self._db)

    @cached_property
    def activity(self) -> ActivityRepository:
        """Repository for the activity audit trail."""
        return ActivityRepository(self._db)

    @cached_property
    def errors(self) -> ErrorRepository:
        """Repository for captured errors."""
        return ErrorRepository(self._db)

    @contextmanager
    def transaction(self) -> Iterator[UnitOfWork]:
        """Run repository calls inside one atomic transaction.

        Yields:
            This unit of work.
        """
        with self._db.transaction():
            yield self

    def close(self) -> None:
        """Close the underlying connection."""
        self._db.close()

    def __enter__(self) -> UnitOfWork:
        """Enter a context manager."""
        return self

    def __exit__(self, *exc_info: object) -> None:
        """Exit the context manager, closing the connection."""
        self.close()


__all__ = ["UnitOfWork"]
