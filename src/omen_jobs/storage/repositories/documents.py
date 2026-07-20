"""Generated-document persistence with automatic versioning."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from omen_jobs.core.clock import isoformat, parse_datetime
from omen_jobs.models.document import Document, DocumentType
from omen_jobs.storage.repositories.base import BaseRepository

_COLUMNS = (
    "id, job_id, document_type, version, path, content_hash, "
    "model_name, source_hash, created_at"
)


class DocumentRepository(BaseRepository):
    """Reads and writes generated resumes and cover letters.

    Documents are append-only. Regenerating produces a new version rather
    than overwriting, so the exact document sent to a company stays
    recoverable when they respond weeks later.
    """

    def create(self, document: Document) -> Document:
        """Insert a document, assigning the next version automatically.

        Args:
            document: The document to persist. Its ``version`` is
                overwritten with the next available value.

        Returns:
            The document with ``id`` and ``version`` populated.
        """
        document.version = self.next_version(document.job_id, document.document_type)
        cursor = self._execute(
            """
            INSERT INTO documents (
                job_id, document_type, version, path, content_hash,
                model_name, source_hash, created_at
            ) VALUES (?,?,?,?,?,?,?,?)
            """,
            (
                document.job_id,
                document.document_type.value,
                document.version,
                str(document.path),
                document.content_hash,
                document.model_name,
                document.source_hash,
                isoformat(document.created_at),
            ),
        )
        document.id = int(cursor.lastrowid or 0)
        return document

    def next_version(self, job_id: int | None, document_type: DocumentType) -> int:
        """Return the next version number for a job/type pair.

        Args:
            job_id: Owning job, or ``None`` for job-independent documents.
            document_type: The kind of document.

        Returns:
            ``1`` if none exist yet, otherwise ``max(version) + 1``.
        """
        if job_id is None:
            row = self._fetch_one(
                "SELECT MAX(version) FROM documents "
                "WHERE job_id IS NULL AND document_type = ?",
                (document_type.value,),
            )
        else:
            row = self._fetch_one(
                "SELECT MAX(version) FROM documents "
                "WHERE job_id = ? AND document_type = ?",
                (job_id, document_type.value),
            )
        current = row[0] if row and row[0] is not None else 0
        return int(current) + 1

    def get(self, document_id: int) -> Document | None:
        """Fetch a document by primary key, or ``None`` if absent."""
        row = self._fetch_one(
            f"SELECT {_COLUMNS} FROM documents WHERE id = ?", (document_id,)
        )
        return self._to_model(row) if row else None

    def latest_for_job(
        self, job_id: int, document_type: DocumentType
    ) -> Document | None:
        """Return the newest version of a document for a job, if any."""
        row = self._fetch_one(
            f"SELECT {_COLUMNS} FROM documents "
            "WHERE job_id = ? AND document_type = ? "
            "ORDER BY version DESC LIMIT 1",
            (job_id, document_type.value),
        )
        return self._to_model(row) if row else None

    def list_for_job(self, job_id: int) -> list[Document]:
        """Return every document generated for a job, newest first."""
        rows = self._fetch_all(
            f"SELECT {_COLUMNS} FROM documents WHERE job_id = ? "
            "ORDER BY document_type, version DESC",
            (job_id,),
        )
        return [self._to_model(row) for row in rows]

    def count_by_type(self) -> dict[str, int]:
        """Return a document-type -> count mapping for the dashboard."""
        rows = self._fetch_all(
            "SELECT document_type, COUNT(*) AS n FROM documents GROUP BY document_type"
        )
        return {row["document_type"]: int(row["n"]) for row in rows}

    @staticmethod
    def _to_model(row: sqlite3.Row) -> Document:
        """Map a database row to a :class:`Document`."""
        return Document(
            id=row["id"],
            job_id=row["job_id"],
            document_type=DocumentType(row["document_type"]),
            version=row["version"],
            path=Path(row["path"]),
            content_hash=row["content_hash"],
            model_name=row["model_name"],
            source_hash=row["source_hash"],
            created_at=parse_datetime(row["created_at"]),
        )


__all__ = ["DocumentRepository"]
