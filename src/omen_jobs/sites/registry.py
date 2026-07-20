"""Site plugin registry.

Maps a config slug to a constructed plugin. This is the only place that
knows which plugin classes exist, so adding a site means adding one entry
here and nothing else.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from omen_jobs.core.exceptions import SiteError
from omen_jobs.core.logging import get_logger
from omen_jobs.sites.ashby import AshbyPlugin
from omen_jobs.sites.base import SitePlugin
from omen_jobs.sites.greenhouse import GreenhousePlugin
from omen_jobs.sites.linkedin import LinkedInPlugin
from omen_jobs.sites.lever import LeverPlugin

if TYPE_CHECKING:  # pragma: no cover
    from omen_jobs.config.settings import Settings

log = get_logger(__name__)

#: Every plugin this build knows how to construct.
PLUGINS: dict[str, type[SitePlugin]] = {
    GreenhousePlugin.slug: GreenhousePlugin,
    LeverPlugin.slug: LeverPlugin,
    AshbyPlugin.slug: AshbyPlugin,
    LinkedInPlugin.slug: LinkedInPlugin,
}

#: Sites configurable today but not yet implemented. Named explicitly so
#: enabling one produces a straight answer instead of "unknown site".
PLANNED: dict[str, str] = {
    "indeed": "discovery needs the browser layer and a saved login session",
    "naukri": "discovery needs the browser layer and a saved login session",
}


def available_sites() -> list[str]:
    """Return the slugs of every implemented plugin, sorted."""
    return sorted(PLUGINS)


def build_plugin(slug: str, settings: Settings) -> SitePlugin:
    """Construct a plugin from configuration.

    Args:
        slug: Site plugin slug.
        settings: Application settings, read for per-site options.

    Returns:
        A ready plugin instance.

    Raises:
        SiteError: If the slug is unknown or not yet implemented.
    """
    key = slug.strip().lower()
    plugin_class = PLUGINS.get(key)

    if plugin_class is None:
        if key in PLANNED:
            raise SiteError(
                f"{key} is not implemented yet: {PLANNED[key]}. "
                f"Set sites.{key}.enabled to false for now.",
                site=key,
            )
        raise SiteError(
            f"Unknown site {key!r}. Available: {', '.join(available_sites())}",
            site=key,
        )

    site_config = settings.site(key)
    if getattr(plugin_class, "capabilities", None) and plugin_class.capabilities.board_based:
        return plugin_class(boards=site_config.boards)  # type: ignore[call-arg]
    return plugin_class()


def build_enabled_plugins(settings: Settings) -> list[SitePlugin]:
    """Construct every enabled, implemented plugin.

    A site that is enabled but unimplemented is logged and skipped rather
    than aborting the run, so one aspirational config entry cannot stop a
    search across the sites that do work.

    Args:
        settings: Application settings.

    Returns:
        The constructed plugins, in slug order.
    """
    plugins: list[SitePlugin] = []
    for slug in settings.enabled_sites():
        try:
            plugins.append(build_plugin(slug, settings))
        except SiteError as exc:
            log.warning("site.skipped", site=slug, reason=str(exc))
    return plugins


__all__ = ["PLANNED", "PLUGINS", "available_sites", "build_enabled_plugins", "build_plugin"]
