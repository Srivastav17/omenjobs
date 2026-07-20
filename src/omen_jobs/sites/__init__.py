"""Job source plugins."""

from omen_jobs.sites.ashby import AshbyPlugin
from omen_jobs.sites.ats import AtsBoardPlugin
from omen_jobs.sites.base import SearchCriteria, SiteCapabilities, SitePlugin
from omen_jobs.sites.greenhouse import GreenhousePlugin
from omen_jobs.sites.lever import LeverPlugin
from omen_jobs.sites.registry import (
    PLUGINS,
    available_sites,
    build_enabled_plugins,
    build_plugin,
)

__all__ = [
    "PLUGINS",
    "AshbyPlugin",
    "AtsBoardPlugin",
    "GreenhousePlugin",
    "LeverPlugin",
    "SearchCriteria",
    "SiteCapabilities",
    "SitePlugin",
    "available_sites",
    "build_enabled_plugins",
    "build_plugin",
]
