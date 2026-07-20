"""SQLite connection management and schema migrations.

Deliberately no ORM. The schema is small and stable, the queries are
simple, and stdlib ``sqlite3`` means one less dependency to break. What we
do wrap is the things that are easy to get wrong: foreign key enforcement
(off by default in SQLite), WAL mode, and transaction boundaries.

Migrations are plain ``.sql`` files applied in filename order and recorded
in ``schema_migrations``, so upgrading an existing database never loses
collected jobs.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from omen_jobs.core.exceptions import StorageError
from omen_jobs.core.logging import get_logger

log = get_logger(__name__)

MIGRATIONS_DIR = Path(__file__).parent / "migrations"

_SCHEMA_MIGRATIONS_DDL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    name       TEXT PRIMARY KEY,
    applied_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


class Database:
    """Owns the SQLite connection and its lifecycle.

    Args:
        path: Location of the database file. Its parent is created if
            needed. Pass ``":memory:"`` for tests.
    """

    def __init__(self, path: Path | str) -> None:
        self._path = Path(path)
        self._connection: sqlite3.Connection | None = None

    @property
    def path(self) -> Path:
        """The configured database file path."""
        return self._path

    @property
    def is_memory(self) -> bool:
        """Whether this is an in-memory database."""
        return str(self._path) == ":memory:"

    def connect(self) -> sqlite3.Connection:
        """Open the connection, applying required pragmas.

        Idempotent: repeated calls return the same connection.

        Returns:
            The live :class:`sqlite3.Connection`.

        Raises:
            StorageError: If the database cannot be opened.
        """
        if self._connection is not None:
            return self._connection

        if not self.is_memory:
            self._path.parent.mkdir(parents=True, exist_ok=True)

        try:
            connection = sqlite3.connect(
                str(self._path),
                # Timestamps are handled explicitly as ISO strings; disable
                # the implicit converters so behaviour stays predictable.
                detect_types=0,
                isolation_level=None,   # explicit transaction control
                check_same_thread=False,
            )
        except sqlite3.Error as exc:
            raise StorageError(
                "Could not open database", path=str(self._path), detail=str(exc)
            ) from exc

        connection.row_factory = sqlite3.Row
        # Enforce declared foreign keys; SQLite leaves this off by default.
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        if not self.is_memory:
            # WAL survives crashes better and allows concurrent readers.
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("PRAGMA synchronous = NORMAL")

        self._connection = connection
        log.debug("database.connected", path=str(self._path))
        return connection

    def close(self) -> None:
        """Close the connection if open. Safe to call repeatedly."""
        if self._connection is not None:
            self._connection.close()
            self._connection = None
            log.debug("database.closed", path=str(self._path))

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Run a block inside a transaction, rolling back on failure.

        Nested use is not supported; keep transactions at the unit-of-work
        boundary (one job, one application).

        Yields:
            The connection to execute statements on.

        Raises:
            StorageError: Wraps any :class:`sqlite3.Error` after rollback.
        """
        connection = self.connect()
        connection.execute("BEGIN")
        try:
            yield connection
        except sqlite3.Error as exc:
            connection.execute("ROLLBACK")
            raise StorageError("Transaction failed", detail=str(exc)) from exc
        except Exception:
            connection.execute("ROLLBACK")
            raise
        else:
            connection.execute("COMMIT")

    def migrate(self, migrations_dir: Path | None = None) -> list[str]:
        """Apply any migrations not yet recorded, in filename order.

        Args:
            migrations_dir: Override the bundled migrations directory.

        Returns:
            Names of the migrations applied by this call, in order.

        Raises:
            StorageError: If a migration file fails to apply.
        """
        directory = migrations_dir or MIGRATIONS_DIR
        connection = self.connect()
        connection.executescript(_SCHEMA_MIGRATIONS_DDL)

        applied = {
            row["name"]
            for row in connection.execute("SELECT name FROM schema_migrations")
        }
        pending = sorted(
            p for p in directory.glob("*.sql") if p.name not in applied
        )

        newly_applied: list[str] = []
        for migration in pending:
            sql = migration.read_text(encoding="utf-8")
            try:
                # executescript() implicitly commits; run it outside our
                # own BEGIN to avoid nesting transactions.
                connection.executescript(sql)
                connection.execute(
                    "INSERT INTO schema_migrations (name) VALUES (?)", (migration.name,)
                )
            except sqlite3.Error as exc:
                raise StorageError(
                    "Migration failed", migration=migration.name, detail=str(exc)
                ) from exc
            newly_applied.append(migration.name)
            log.info("database.migration_applied", migration=migration.name)

        return newly_applied

    def applied_migrations(self) -> list[str]:
        """Return the names of all recorded migrations, in order applied."""
        connection = self.connect()
        connection.executescript(_SCHEMA_MIGRATIONS_DDL)
        return [
            row["name"]
            for row in connection.execute(
                "SELECT name FROM schema_migrations ORDER BY name"
            )
        ]

    def table_names(self) -> list[str]:
        """Return every user table present in the database."""
        rows = self.connect().execute(
            "SELECT name FROM sqlite_master "
            "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
        return [row["name"] for row in rows]

    def __enter__(self) -> Database:
        """Enter a context manager, opening the connection."""
        self.connect()
        return self

    def __exit__(self, *exc_info: object) -> None:
        """Exit the context manager, closing the connection."""
        self.close()


__all__ = ["Database", "MIGRATIONS_DIR"]
