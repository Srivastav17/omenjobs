"""Shared repository plumbing.

Repositories are the only place that knows SQL. Everything above them
speaks in domain models, which keeps the rest of the codebase testable
without a database and makes the storage engine replaceable.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from omen_jobs.core.exceptions import StorageError
from omen_jobs.storage.database import Database


class BaseRepository:
    """Common helpers for all repositories.

    Args:
        database: The :class:`Database` this repository reads and writes.
    """

    def __init__(self, database: Database) -> None:
        self._db = database

    @property
    def db(self) -> Database:
        """The underlying database handle."""
        return self._db

    @property
    def connection(self) -> sqlite3.Connection:
        """The live SQLite connection."""
        return self._db.connect()

    def _execute(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Cursor:
        """Execute a statement, wrapping SQLite failures.

        Args:
            sql: The SQL statement.
            params: Positional bind parameters.

        Returns:
            The resulting cursor.

        Raises:
            StorageError: If SQLite rejects the statement.
        """
        try:
            return self.connection.execute(sql, params)
        except sqlite3.Error as exc:
            raise StorageError(
                "Query failed", sql=sql.strip().split("\n")[0], detail=str(exc)
            ) from exc

    def _fetch_one(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Row | None:
        """Execute a query and return its first row, or ``None``."""
        return self._execute(sql, params).fetchone()

    def _fetch_all(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        """Execute a query and return all rows."""
        return self._execute(sql, params).fetchall()

    def _count(self, sql: str, params: tuple[Any, ...] = ()) -> int:
        """Execute a ``COUNT(*)`` query and return the scalar result."""
        row = self._fetch_one(sql, params)
        return int(row[0]) if row else 0

    @staticmethod
    def dump_json(value: Any) -> str:
        """Serialise a value to JSON for storage in a TEXT column."""
        return json.dumps(value, ensure_ascii=False, default=str)

    @staticmethod
    def load_json(raw: str | None, default: Any) -> Any:
        """Deserialise a JSON TEXT column, tolerating corruption.

        A malformed cached blob should degrade the feature, not crash a
        long-running job run.

        Args:
            raw: The stored JSON text, or ``None``.
            default: Value returned when parsing is impossible.

        Returns:
            The parsed value, or ``default``.
        """
        if not raw:
            return default
        try:
            return json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return default


__all__ = ["BaseRepository"]
