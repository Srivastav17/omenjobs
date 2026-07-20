"""Greenhouse job boards.

Endpoint: ``boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true``

``content=true`` is what makes this worth using - the full description
comes back with the listing, so a search yields jobs that are already
extracted and ready to analyse. The description arrives as HTML with the
entities escaped a second time, which :func:`html_to_text` handles.
"""

from __future__ import annotations

from typing import Any

from omen_jobs.models.job import Job, WorkMode
from omen_jobs.sites.ats import AtsBoardPlugin
from omen_jobs.sites.http import html_to_text, iso_to_utc

_API = "https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true"


class GreenhousePlugin(AtsBoardPlugin):
    """Reads postings from Greenhouse-hosted company boards."""

    slug = "greenhouse"
    name = "Greenhouse"

    def board_url(self, board: str) -> str:
        """Return the JSON endpoint for a company's board."""
        return _API.format(board=board)

    def parse_board(self, board: str, payload: Any) -> list[Job]:
        """Map a Greenhouse board payload onto jobs.

        Args:
            board: Company board slug.
            payload: Decoded ``{"jobs": [...]}`` response.

        Returns:
            Every mappable posting on the board.
        """
        if not isinstance(payload, dict):
            return []
        entries = payload.get("jobs")
        if not isinstance(entries, list):
            return []

        jobs: list[Job] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            job = self._parse_one(board, entry)
            if job is not None:
                jobs.append(job)
        return jobs

    def _parse_one(self, board: str, entry: dict[str, Any]) -> Job | None:
        """Map a single Greenhouse posting, or ``None`` if unusable."""
        location = entry.get("location")
        location_name = (
            location.get("name", "") if isinstance(location, dict) else str(location or "")
        )
        description = html_to_text(str(entry.get("content") or ""))

        return self._build_job(
            site=self.slug,
            external_id=entry.get("id"),
            title=entry.get("title") or "",
            # Greenhouse reports the real company name; the board slug is
            # the fallback for boards that omit it.
            company=str(entry.get("company_name") or board),
            url=entry.get("absolute_url") or "",
            location=location_name,
            description=description,
            work_mode=_infer_work_mode(location_name, description),
            posted_at=iso_to_utc(entry.get("first_published"))
            or iso_to_utc(entry.get("updated_at")),
        )


def _infer_work_mode(location: str, description: str) -> WorkMode:
    """Guess the work arrangement from the text Greenhouse provides.

    Greenhouse has no structured field for this, so it is inferred. The
    location string is trusted over the description, which often mentions
    "remote" only in passing (benefits, hybrid policies, office lists).

    Args:
        location: The posting's location string.
        description: The plain-text description.

    Returns:
        The inferred mode, or ``UNKNOWN`` when there is no clear signal.
    """
    haystack = location.lower()
    if "hybrid" in haystack:
        return WorkMode.HYBRID
    if "remote" in haystack:
        return WorkMode.REMOTE
    if haystack.strip():
        return WorkMode.ONSITE
    # No location at all: fall back to the description's opening, where a
    # genuinely remote role almost always says so.
    opening = description[:400].lower()
    if "fully remote" in opening or "100% remote" in opening:
        return WorkMode.REMOTE
    return WorkMode.UNKNOWN


__all__ = ["GreenhousePlugin"]
