"""Lever job boards.

Endpoint: ``api.lever.co/v0/postings/{board}?mode=json``

Lever returns a bare JSON array and, unlike Greenhouse, gives structured
salary and workplace-type fields - so neither has to be guessed. It does
not report the company name, so the board slug stands in for it.
"""

from __future__ import annotations

from typing import Any

from omen_jobs.models.job import Job, WorkMode
from omen_jobs.sites.ats import AtsBoardPlugin
from omen_jobs.sites.http import epoch_ms_to_utc

_API = "https://api.lever.co/v0/postings/{board}?mode=json"

_WORKPLACE_TYPES = {
    "remote": WorkMode.REMOTE,
    "hybrid": WorkMode.HYBRID,
    "onsite": WorkMode.ONSITE,
    "on-site": WorkMode.ONSITE,
}


class LeverPlugin(AtsBoardPlugin):
    """Reads postings from Lever-hosted company boards."""

    slug = "lever"
    name = "Lever"

    def board_url(self, board: str) -> str:
        """Return the JSON endpoint for a company's board."""
        return _API.format(board=board)

    def parse_board(self, board: str, payload: Any) -> list[Job]:
        """Map a Lever board payload onto jobs.

        Args:
            board: Company board slug.
            payload: Decoded JSON array of postings.

        Returns:
            Every mappable posting on the board.
        """
        if not isinstance(payload, list):
            return []

        jobs: list[Job] = []
        for entry in payload:
            if not isinstance(entry, dict):
                continue
            job = self._parse_one(board, entry)
            if job is not None:
                jobs.append(job)
        return jobs

    def _parse_one(self, board: str, entry: dict[str, Any]) -> Job | None:
        """Map a single Lever posting, or ``None`` if unusable."""
        categories = entry.get("categories")
        categories = categories if isinstance(categories, dict) else {}

        # descriptionPlain is the role summary; additionalPlain holds the
        # requirements and benefits. Both matter to the scoring layer.
        description = "\n\n".join(
            part
            for part in (
                str(entry.get("descriptionPlain") or "").strip(),
                str(entry.get("additionalPlain") or "").strip(),
            )
            if part
        )

        salary = entry.get("salaryRange")
        salary = salary if isinstance(salary, dict) else {}

        return self._build_job(
            site=self.slug,
            external_id=entry.get("id"),
            # Lever calls the job title "text".
            title=entry.get("text") or "",
            company=board,
            url=entry.get("hostedUrl") or entry.get("applyUrl") or "",
            location=str(categories.get("location") or ""),
            description=description,
            work_mode=_WORKPLACE_TYPES.get(
                str(entry.get("workplaceType") or "").lower(), WorkMode.UNKNOWN
            ),
            posted_at=epoch_ms_to_utc(entry.get("createdAt")),
            salary_min=_as_amount(salary.get("min")),
            salary_max=_as_amount(salary.get("max")),
            salary_currency=str(salary.get("currency")) if salary.get("currency") else None,
        )


def _as_amount(value: Any) -> float | None:
    """Coerce a salary bound to a float, dropping anything nonsensical."""
    if not isinstance(value, (int, float)) or value <= 0:
        return None
    return float(value)


__all__ = ["LeverPlugin"]
