"""Ashby job boards.

Endpoint: ``api.ashbyhq.com/posting-api/job-board/{board}``

Ashby gives the cleanest payload of the three: a plain-text description
that needs no HTML handling, an explicit ``isRemote`` boolean, and an
``isListed`` flag marking postings the company has published. Unlisted
entries are skipped - they are drafts or internal roles, and applying to
one is at best noise.
"""

from __future__ import annotations

from typing import Any

from omen_jobs.models.job import Job, WorkMode
from omen_jobs.sites.ats import AtsBoardPlugin
from omen_jobs.sites.http import html_to_text, iso_to_utc

_API = "https://api.ashbyhq.com/posting-api/job-board/{board}"

_WORKPLACE_TYPES = {
    "remote": WorkMode.REMOTE,
    "hybrid": WorkMode.HYBRID,
    "onsite": WorkMode.ONSITE,
    "on-site": WorkMode.ONSITE,
}


class AshbyPlugin(AtsBoardPlugin):
    """Reads postings from Ashby-hosted company boards."""

    slug = "ashby"
    name = "Ashby"

    def board_url(self, board: str) -> str:
        """Return the JSON endpoint for a company's board."""
        return _API.format(board=board)

    def parse_board(self, board: str, payload: Any) -> list[Job]:
        """Map an Ashby board payload onto jobs.

        Args:
            board: Company board slug.
            payload: Decoded ``{"jobs": [...]}`` response.

        Returns:
            Every mappable, publicly listed posting on the board.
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
            # Drafts and internal roles are not applications we can make.
            if entry.get("isListed") is False:
                continue
            job = self._parse_one(board, entry)
            if job is not None:
                jobs.append(job)
        return jobs

    def _parse_one(self, board: str, entry: dict[str, Any]) -> Job | None:
        """Map a single Ashby posting, or ``None`` if unusable."""
        # descriptionPlain is authoritative; the HTML variant is a fallback
        # for boards that only populate one of the two.
        description = str(entry.get("descriptionPlain") or "").strip()
        if not description:
            description = html_to_text(str(entry.get("descriptionHtml") or ""))

        location = str(entry.get("location") or "")

        return self._build_job(
            site=self.slug,
            external_id=entry.get("id"),
            title=entry.get("title") or "",
            company=board,
            url=entry.get("jobUrl") or entry.get("applyUrl") or "",
            location=location,
            description=description,
            work_mode=_work_mode(entry, location),
            posted_at=iso_to_utc(entry.get("publishedAt")),
        )


def _work_mode(entry: dict[str, Any], location: str) -> WorkMode:
    """Resolve the work arrangement from Ashby's structured fields.

    ``workplaceType`` is preferred because it is explicit; ``isRemote``
    is the older field and only distinguishes remote from everything else.

    Args:
        entry: A single posting payload.
        location: The posting's location string.

    Returns:
        The resolved mode, or ``UNKNOWN`` when nothing is stated.
    """
    declared = _WORKPLACE_TYPES.get(str(entry.get("workplaceType") or "").lower())
    if declared is not None:
        return declared
    if entry.get("isRemote") is True:
        return WorkMode.REMOTE
    if "hybrid" in location.lower():
        return WorkMode.HYBRID
    if location.strip():
        return WorkMode.ONSITE
    return WorkMode.UNKNOWN


__all__ = ["AshbyPlugin"]
