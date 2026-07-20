"""Persisted browser sessions.

LinkedIn, Indeed, and Naukri are signed into through social providers
(Google and friends), so there is no password this project could submit
even if it wanted to. Instead the user logs in by hand once, in a real
browser window, and Playwright's ``storage_state`` - cookies plus local
storage - is written to disk and replayed on every later run.

The practical consequence is that no credential ever enters this codebase.
The stored state is still sensitive: anyone holding the file can act as the
user on that site until the session expires. It lives under ``data/``,
which is gitignored, and is written with owner-only permissions where the
platform supports it.
"""

from __future__ import annotations

import json
import os
import stat
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from omen_jobs.core.clock import utcnow
from omen_jobs.core.exceptions import BrowserError
from omen_jobs.core.logging import get_logger

log = get_logger(__name__)

# Sessions older than this are treated as stale and re-prompted for. Sites
# expire them on their own schedule; this is a floor, not a guarantee.
DEFAULT_MAX_AGE_DAYS = 30


class SessionStore:
    """Reads and writes Playwright storage state, one file per site.

    Args:
        directory: Where session files live, typically ``data/sessions``.
        max_age_days: Age beyond which a session is reported as stale.
    """

    def __init__(
        self, directory: Path, *, max_age_days: int = DEFAULT_MAX_AGE_DAYS
    ) -> None:
        self._directory = directory
        self._max_age = timedelta(days=max_age_days)

    def path_for(self, site: str) -> Path:
        """Return the session file path for a site.

        Args:
            site: Site plugin slug.

        Returns:
            Absolute path to the site's session file, which may not exist.
        """
        return self._directory / f"{site.strip().lower()}.json"

    def exists(self, site: str) -> bool:
        """Whether a saved session file exists for a site."""
        return self.path_for(site).is_file()

    def save(self, site: str, state: dict[str, Any]) -> Path:
        """Write storage state for a site.

        The file is written with owner-only permissions on POSIX. Windows
        inherits directory ACLs, which is the best available guarantee
        without pulling in a dependency on pywin32.

        Args:
            site: Site plugin slug.
            state: Playwright ``storage_state`` mapping.

        Returns:
            The path written to.

        Raises:
            BrowserError: If the state cannot be serialised or written.
        """
        target = self.path_for(site)
        payload = {
            "site": site.strip().lower(),
            "saved_at": utcnow().isoformat(),
            "state": state,
        }
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            # Owner read/write only. A no-op on Windows, which is why the
            # containing directory is the real boundary there.
            os.chmod(target, stat.S_IRUSR | stat.S_IWUSR)
        except OSError as exc:
            raise BrowserError(
                "Could not write the browser session", site=site, path=str(target)
            ) from exc

        log.info("session.saved", site=site, path=str(target))
        return target

    def load(self, site: str) -> dict[str, Any] | None:
        """Read storage state for a site.

        A corrupt file is reported and treated as absent rather than
        raising: the recovery is identical either way - log in again.

        Args:
            site: Site plugin slug.

        Returns:
            The Playwright ``storage_state`` mapping, or ``None`` when no
            usable session is stored.
        """
        target = self.path_for(site)
        if not target.is_file():
            return None
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
            state = payload["state"]
        except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
            log.warning("session.unreadable", site=site, error=str(exc))
            return None
        if not isinstance(state, dict):
            log.warning("session.malformed", site=site)
            return None
        return state

    def saved_at(self, site: str) -> datetime | None:
        """Return when a session was stored, or ``None`` if unknown."""
        target = self.path_for(site)
        if not target.is_file():
            return None
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
            return datetime.fromisoformat(payload["saved_at"])
        except (OSError, json.JSONDecodeError, KeyError, ValueError):
            return None

    def is_stale(self, site: str) -> bool:
        """Whether a session is old enough to warrant logging in again.

        A session with no readable timestamp counts as stale, because the
        cheap recovery is to log in again and the expensive one is a run
        that silently scrapes a logged-out page.

        Args:
            site: Site plugin slug.

        Returns:
            ``True`` if absent, undateable, or older than ``max_age_days``.
        """
        stamp = self.saved_at(site)
        if stamp is None:
            return True
        return (utcnow() - stamp) > self._max_age

    def delete(self, site: str) -> bool:
        """Remove a stored session.

        Args:
            site: Site plugin slug.

        Returns:
            ``True`` if a file was removed, ``False`` if none existed.
        """
        target = self.path_for(site)
        if not target.is_file():
            return False
        target.unlink()
        log.info("session.deleted", site=site)
        return True

    def list_sites(self) -> list[str]:
        """Return the slugs of every site with a stored session, sorted."""
        if not self._directory.is_dir():
            return []
        return sorted(p.stem for p in self._directory.glob("*.json"))


__all__ = ["DEFAULT_MAX_AGE_DAYS", "SessionStore"]
