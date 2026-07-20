"""Generated document model (tailored resumes and cover letters)."""

from __future__ import annotations

import hashlib
from datetime import datetime
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from omen_jobs.core.clock import utcnow


class DocumentType(StrEnum):
    """Kind of generated artefact."""

    RESUME = "resume"
    COVER_LETTER = "cover_letter"
    ANSWER_SET = "answer_set"   # cached answers to application questions


class Document(BaseModel):
    """A generated document on disk, versioned per job.

    Documents are never overwritten. Each regeneration increments
    ``version``, so the exact resume sent to a company remains recoverable
    months later when they call back.
    """

    model_config = ConfigDict(validate_assignment=True)

    id: int | None = None
    job_id: int | None = None
    document_type: DocumentType
    version: int = Field(default=1, ge=1)
    path: Path
    content_hash: str = ""
    model_name: str = ""
    # Hash of the master resume used as source, for provenance auditing.
    source_hash: str | None = None
    created_at: datetime = Field(default_factory=utcnow)

    @staticmethod
    def hash_content(content: str) -> str:
        """Return the SHA-256 hex digest of document content."""
        return hashlib.sha256(content.encode("utf-8")).hexdigest()

    def exists(self) -> bool:
        """Whether the referenced file is still present on disk."""
        return self.path.is_file()


__all__ = ["Document", "DocumentType"]
