"""Job persistence."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable

from omen_jobs.core.clock import isoformat, parse_datetime
from omen_jobs.models.job import Job, JobStatus, WorkMode
from omen_jobs.storage.repositories.base import BaseRepository

_COLUMNS = (
    "id, site, external_id, title, company, location, url, description, "
    "salary_min, salary_max, salary_currency, salary_raw, work_mode, "
    "posted_at, collected_at, status, ai_score, content_hash, notes"
)


class JobRepository(BaseRepository):
    """Reads and writes job postings.

    Writes go through :meth:`upsert`, keyed on ``(site, external_id)``, so
    re-running a search updates existing rows instead of duplicating them.
    """

    def upsert(self, job: Job) -> Job:
        """Insert a job, or update it if already collected.

        On conflict, scraped fields are refreshed but locally-owned fields
        (``status``, ``ai_score``, ``notes``) are preserved - a re-scrape
        must never silently discard an existing analysis or a user's note.

        Args:
            job: The job to persist. Its ``content_hash`` is recomputed.

        Returns:
            The job with ``id`` and ``content_hash`` populated.
        """
        job.content_hash = job.compute_content_hash()
        # Normalise the natural key here as well as in the model. SQLite's
        # UNIQUE index is case-sensitive, and model_copy() bypasses field
        # validators - so the boundary that owns the key enforces it.
        site = job.site.strip().lower()
        external_id = job.external_id.strip().lower()
        cursor = self._execute(
            """
            INSERT INTO jobs (
                site, external_id, title, company, location, url, description,
                salary_min, salary_max, salary_currency, salary_raw, work_mode,
                posted_at, collected_at, status, ai_score, content_hash, notes
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT (site, external_id) DO UPDATE SET
                title           = excluded.title,
                company         = excluded.company,
                location        = excluded.location,
                url             = excluded.url,
                -- Keep an existing description if the new one is empty:
                -- search results carry no description, extraction does.
                description     = CASE
                                    WHEN excluded.description != ''
                                    THEN excluded.description
                                    ELSE jobs.description
                                  END,
                salary_min      = COALESCE(excluded.salary_min, jobs.salary_min),
                salary_max      = COALESCE(excluded.salary_max, jobs.salary_max),
                salary_currency = COALESCE(excluded.salary_currency, jobs.salary_currency),
                salary_raw      = COALESCE(excluded.salary_raw, jobs.salary_raw),
                work_mode       = excluded.work_mode,
                posted_at       = COALESCE(excluded.posted_at, jobs.posted_at),
                content_hash    = excluded.content_hash
            RETURNING id
            """,
            (
                site,
                external_id,
                job.title,
                job.company,
                job.location,
                job.url,
                job.description,
                job.salary_min,
                job.salary_max,
                job.salary_currency,
                job.salary_raw,
                job.work_mode.value,
                isoformat(job.posted_at) if job.posted_at else None,
                isoformat(job.collected_at),
                job.status.value,
                job.ai_score,
                job.content_hash,
                job.notes,
            ),
        )
        row = cursor.fetchone()
        if row is not None:
            job.id = int(row[0])
        # Reflect the canonical key back so callers cannot hold a variant
        # that would fail a subsequent lookup.
        job.site = site
        job.external_id = external_id
        return job

    def upsert_many(self, jobs: Iterable[Job]) -> list[Job]:
        """Persist a batch of jobs in a single transaction.

        Args:
            jobs: Jobs to persist.

        Returns:
            The persisted jobs, with ids populated.
        """
        with self._db.transaction():
            return [self.upsert(job) for job in jobs]

    def get(self, job_id: int) -> Job | None:
        """Fetch a job by primary key, or ``None`` if absent."""
        row = self._fetch_one(f"SELECT {_COLUMNS} FROM jobs WHERE id = ?", (job_id,))
        return self._to_model(row) if row else None

    def get_by_external(self, site: str, external_id: str) -> Job | None:
        """Fetch a job by its natural key, or ``None`` if absent."""
        row = self._fetch_one(
            f"SELECT {_COLUMNS} FROM jobs WHERE site = ? AND external_id = ?",
            (site.lower(), external_id.lower()),
        )
        return self._to_model(row) if row else None

    def exists(self, site: str, external_id: str) -> bool:
        """Whether a job with this natural key has already been collected."""
        return (
            self._count(
                "SELECT COUNT(*) FROM jobs WHERE site = ? AND external_id = ?",
                (site.lower(), external_id.lower()),
            )
            > 0
        )

    def list_by_status(self, status: JobStatus, *, limit: int = 100) -> list[Job]:
        """Return jobs in a given status, newest first.

        Args:
            status: The lifecycle status to filter on.
            limit: Maximum rows to return.

        Returns:
            Matching jobs.
        """
        rows = self._fetch_all(
            f"SELECT {_COLUMNS} FROM jobs WHERE status = ? "
            "ORDER BY collected_at DESC LIMIT ?",
            (status.value, limit),
        )
        return [self._to_model(row) for row in rows]

    def list_top_scoring(
        self, *, min_score: float = 0, limit: int = 25
    ) -> list[Job]:
        """Return the highest-scoring analysed jobs.

        Args:
            min_score: Exclude jobs scoring below this.
            limit: Maximum rows to return.

        Returns:
            Jobs ordered by score, highest first.
        """
        rows = self._fetch_all(
            f"SELECT {_COLUMNS} FROM jobs "
            "WHERE ai_score IS NOT NULL AND ai_score >= ? "
            "ORDER BY ai_score DESC LIMIT ?",
            (min_score, limit),
        )
        return [self._to_model(row) for row in rows]

    def update_status(self, job_id: int, status: JobStatus) -> None:
        """Move a job to a new lifecycle status."""
        self._execute(
            "UPDATE jobs SET status = ? WHERE id = ?", (status.value, job_id)
        )

    def set_score(self, job_id: int, score: float) -> None:
        """Record the headline AI score and mark the job analysed."""
        self._execute(
            "UPDATE jobs SET ai_score = ?, status = ? WHERE id = ?",
            (score, JobStatus.ANALYZED.value, job_id),
        )

    def count_by_status(self) -> dict[str, int]:
        """Return a status -> count mapping for the dashboard."""
        rows = self._fetch_all(
            "SELECT status, COUNT(*) AS n FROM jobs GROUP BY status"
        )
        return {row["status"]: int(row["n"]) for row in rows}

    def total(self) -> int:
        """Return the total number of collected jobs."""
        return self._count("SELECT COUNT(*) FROM jobs")

    @staticmethod
    def _to_model(row: sqlite3.Row) -> Job:
        """Map a database row to a :class:`Job`."""
        return Job(
            id=row["id"],
            site=row["site"],
            external_id=row["external_id"],
            title=row["title"],
            company=row["company"],
            location=row["location"],
            url=row["url"],
            description=row["description"],
            salary_min=row["salary_min"],
            salary_max=row["salary_max"],
            salary_currency=row["salary_currency"],
            salary_raw=row["salary_raw"],
            work_mode=WorkMode(row["work_mode"]),
            posted_at=parse_datetime(row["posted_at"]),
            collected_at=parse_datetime(row["collected_at"]),
            status=JobStatus(row["status"]),
            ai_score=row["ai_score"],
            content_hash=row["content_hash"],
            notes=row["notes"],
        )


__all__ = ["JobRepository"]
