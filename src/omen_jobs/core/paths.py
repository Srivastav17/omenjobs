"""Filesystem layout resolution.

All runtime state lives under a single ``data/`` root so the project can be
backed up, inspected, or wiped without touching source. Paths configured as
relative in ``config.yaml`` resolve against the project root, keeping the
config portable between machines.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


def find_project_root(start: Path | None = None) -> Path:
    """Locate the project root by walking upwards for a marker file.

    Args:
        start: Directory to begin searching from. Defaults to this file's
            location, which makes the function work regardless of the
            caller's working directory.

    Returns:
        The directory containing ``pyproject.toml``, or the nearest sensible
        fallback if no marker is found (e.g. an installed package).
    """
    origin = (start or Path(__file__).resolve().parent).resolve()
    for candidate in (origin, *origin.parents):
        if (candidate / "pyproject.toml").is_file():
            return candidate
    # Installed as a package with no source tree: fall back to CWD.
    return Path.cwd()


@dataclass(frozen=True, slots=True)
class ProjectPaths:
    """Resolved absolute locations for every directory the app writes to."""

    root: Path
    config_dir: Path
    data_dir: Path
    logs_dir: Path
    screenshots_dir: Path
    cookies_dir: Path
    sessions_dir: Path
    generated_dir: Path
    browser_profile_dir: Path

    def ensure(self) -> None:
        """Create every runtime directory, idempotently."""
        for directory in (
            self.data_dir,
            self.logs_dir,
            self.screenshots_dir,
            self.cookies_dir,
            self.sessions_dir,
            self.generated_dir,
            self.browser_profile_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)

    def resolve(self, path: str | Path) -> Path:
        """Resolve a possibly-relative configured path against the root.

        Args:
            path: Absolute or root-relative path from configuration.

        Returns:
            An absolute path.
        """
        candidate = Path(path)
        return candidate if candidate.is_absolute() else (self.root / candidate)


def resolve_paths(root: Path | None = None) -> ProjectPaths:
    """Build the :class:`ProjectPaths` for this installation.

    Args:
        root: Explicit project root. Discovered automatically when omitted,
            which is what production uses; tests pass a tmp_path.

    Returns:
        A fully populated, absolute :class:`ProjectPaths`.
    """
    base = (root or find_project_root()).resolve()
    data = base / "data"
    return ProjectPaths(
        root=base,
        config_dir=base / "config",
        data_dir=data,
        logs_dir=data / "logs",
        screenshots_dir=data / "screenshots",
        cookies_dir=data / "cookies",
        sessions_dir=data / "sessions",
        generated_dir=data / "generated",
        browser_profile_dir=data / "browser-profile",
    )


__all__ = ["ProjectPaths", "find_project_root", "resolve_paths"]
