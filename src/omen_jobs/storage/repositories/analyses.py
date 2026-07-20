"""AI analysis persistence."""

from __future__ import annotations

import sqlite3

from omen_jobs.core.clock import isoformat, parse_datetime
from omen_jobs.models.analysis import JobAnalysis, Recommendation
from omen_jobs.storage.repositories.base import BaseRepository

_COLUMNS = (
    "id, job_id, score, recommendation, summary, strengths, weaknesses, "
    "missing_skills, matched_keywords, model_name, source_content_hash, created_at"
)


class AnalysisRepository(BaseRepository):
    """Reads and writes resume/job-description match analyses.

    Analyses are append-only and carry the content hash of the job they
    were computed from, so an edited posting can be detected and re-scored
    instead of silently reusing a stale verdict.
    """

    def create(self, analysis: JobAnalysis) -> JobAnalysis:
        """Insert an analysis.

        Args:
            analysis: The analysis to persist.

        Returns:
            The analysis with ``id`` populated.
        """
        cursor = self._execute(
            """
            INSERT INTO job_analyses (
                job_id, score, recommendation, summary, strengths, weaknesses,
                missing_skills, matched_keywords, model_name,
                source_content_hash, created_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                analysis.job_id,
                analysis.score,
                analysis.recommendation.value,
                analysis.summary,
                self.dump_json(analysis.strengths),
                self.dump_json(analysis.weaknesses),
                self.dump_json(analysis.missing_skills),
                self.dump_json(analysis.matched_keywords),
                analysis.model_name,
                analysis.source_content_hash,
                isoformat(analysis.created_at),
            ),
        )
        analysis.id = int(cursor.lastrowid or 0)
        return analysis

    def latest_for_job(self, job_id: int) -> JobAnalysis | None:
        """Return the most recent analysis for a job, or ``None``."""
        row = self._fetch_one(
            f"SELECT {_COLUMNS} FROM job_analyses WHERE job_id = ? "
            "ORDER BY created_at DESC, id DESC LIMIT 1",
            (job_id,),
        )
        return self._to_model(row) if row else None

    def is_stale(self, job_id: int, content_hash: str) -> bool:
        """Whether a job needs re-analysis because its content changed.

        Args:
            job_id: The job to check.
            content_hash: The job's current content hash.

        Returns:
            ``True`` if there is no analysis, or the stored one was
            computed against different content.
        """
        latest = self.latest_for_job(job_id)
        return latest is None or latest.source_content_hash != content_hash

    def list_for_job(self, job_id: int) -> list[JobAnalysis]:
        """Return every analysis recorded for a job, newest first."""
        rows = self._fetch_all(
            f"SELECT {_COLUMNS} FROM job_analyses WHERE job_id = ? "
            "ORDER BY created_at DESC, id DESC",
            (job_id,),
        )
        return [self._to_model(row) for row in rows]

    def average_score(self) -> float | None:
        """Return the mean score across the latest analysis per job."""
        row = self._fetch_one(
            "SELECT AVG(a.score) FROM job_analyses a "
            "JOIN (SELECT job_id, MAX(id) AS latest_id FROM job_analyses "
            "      GROUP BY job_id) newest "
            "  ON a.id = newest.latest_id"
        )
        return float(row[0]) if row and row[0] is not None else None

    def _to_model(self, row: sqlite3.Row) -> JobAnalysis:
        """Map a database row to a :class:`JobAnalysis`."""
        return JobAnalysis(
            id=row["id"],
            job_id=row["job_id"],
            score=row["score"],
            recommendation=Recommendation(row["recommendation"]),
            summary=row["summary"],
            strengths=self.load_json(row["strengths"], []),
            weaknesses=self.load_json(row["weaknesses"], []),
            missing_skills=self.load_json(row["missing_skills"], []),
            matched_keywords=self.load_json(row["matched_keywords"], []),
            model_name=row["model_name"],
            source_content_hash=row["source_content_hash"],
            created_at=parse_datetime(row["created_at"]),
        )


__all__ = ["AnalysisRepository"]
