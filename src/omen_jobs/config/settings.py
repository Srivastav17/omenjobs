"""Application settings.

Precedence, highest first: explicit init args, environment variables,
``.env``, ``config/config.yaml``, then model defaults. Env keys use the
``OMEN_`` prefix with ``__`` as the nesting delimiter, so
``OMEN_BROWSER__HEADLESS=true`` overrides ``browser.headless``.

Validation happens at load time and fails loudly. A misconfigured run that
starts and then dies twenty jobs in is far more expensive than one that
refuses to start.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

from omen_jobs.core.exceptions import ConfigurationError
from omen_jobs.core.paths import ProjectPaths, resolve_paths
from omen_jobs.models.application import SubmitMode
from omen_jobs.models.job import WorkMode


class SearchSettings(BaseModel):
    """What to look for."""

    model_config = ConfigDict(str_strip_whitespace=True)

    keywords: list[str] = Field(default_factory=list)
    locations: list[str] = Field(default_factory=list)
    experience_years: int = Field(default=0, ge=0, le=60)
    min_salary: float = Field(default=0, ge=0)
    currency: str = "INR"
    work_modes: list[WorkMode] = Field(
        default_factory=lambda: [WorkMode.REMOTE, WorkMode.HYBRID, WorkMode.ONSITE]
    )
    preferred_companies: list[str] = Field(default_factory=list)
    blocked_companies: list[str] = Field(default_factory=list)
    posted_within_days: int = Field(default=30, ge=1, le=365)
    max_results_per_site: int = Field(default=50, ge=1, le=1000)

    @field_validator("blocked_companies", "preferred_companies")
    @classmethod
    def _normalise_companies(cls, value: list[str]) -> list[str]:
        """Lowercase company filters so matching is case-insensitive."""
        return [item.strip().lower() for item in value if item.strip()]

    def is_blocked(self, company: str) -> bool:
        """Whether a company appears on the block list.

        Args:
            company: Company name as scraped.

        Returns:
            ``True`` if the company should be skipped.
        """
        needle = company.strip().lower()
        return any(blocked in needle for blocked in self.blocked_companies)


class ApplicationSettings(BaseModel):
    """Submission policy and safety limits."""

    max_per_day: int = Field(default=10, ge=1, le=200)
    min_score_to_apply: float = Field(default=70, ge=0, le=100)
    submit_mode: SubmitMode = SubmitMode.AUTO_AFTER_REVIEW
    pause_before_submit: bool = True


class SiteSettings(BaseModel):
    """Per-site overrides.

    ``submit_mode`` defaults to ``None``, meaning "inherit the global
    policy". This lets ATS sites auto-submit while the big job boards stay
    assisted, without duplicating the whole config block per site.
    """

    enabled: bool = False
    submit_mode: SubmitMode | None = None
    # Company board slugs, for the ATS sites. Greenhouse, Lever, and Ashby
    # host one board per company and publish no global search index, so
    # discovery there means polling a list of employers you care about.
    boards: list[str] = Field(default_factory=list)

    @field_validator("boards")
    @classmethod
    def _normalise_boards(cls, value: list[str]) -> list[str]:
        """Lowercase and de-duplicate board slugs, preserving order."""
        seen: set[str] = set()
        result: list[str] = []
        for item in value:
            slug = item.strip().lower()
            if slug and slug not in seen:
                seen.add(slug)
                result.append(slug)
        return result


class AIModelRoutes(BaseModel):
    """Model assignments per task tier.

    Splitting these keeps cheap work on a cheap model. Triage runs over
    every scraped job, so it is the one that dominates cost; analysis and
    generation run only on jobs that survive triage.
    """

    triage: str = "gpt-4o-mini"
    analysis: str = "gpt-4o-mini"
    generation: str = "gpt-4o-mini"


class AISettings(BaseModel):
    """LLM provider configuration.

    Two providers are supported. ``openai`` is the default and sends job
    descriptions and resume content to OpenAI's API. ``ollama`` keeps every
    token on this machine but needs a local server and much larger local
    models to reach comparable quality.
    """

    provider: str = "openai"
    # Empty means "use the provider's default endpoint".
    base_url: str = ""
    api_key: SecretStr | None = None
    models: AIModelRoutes = Field(default_factory=AIModelRoutes)
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    # Ollama-only: how long to keep a model resident after a call.
    keep_alive: str = "60s"
    request_timeout_seconds: float = Field(default=180.0, gt=0)
    max_retries: int = Field(default=3, ge=0, le=10)
    # Reject any generated resume claim not traceable to the master resume.
    enforce_no_fabrication: bool = True

    @field_validator("provider")
    @classmethod
    def _validate_provider(cls, value: str) -> str:
        """Reject unknown providers at load time."""
        allowed = {"openai", "ollama"}
        provider = value.strip().lower()
        if provider not in allowed:
            raise ValueError(
                f"provider must be one of {sorted(allowed)}, got {value!r}"
            )
        return provider

    @model_validator(mode="after")
    def _check_credentials(self) -> AISettings:
        """Fail at startup rather than on the first API call.

        A missing key surfaces here, before a scrape has run and burned
        twenty minutes, instead of as a 401 partway through generation.
        """
        if self.provider == "openai" and not self.api_key:
            raise ValueError(
                "ai.provider is 'openai' but no API key is set. "
                "Put OMEN_AI__API_KEY=sk-... in your .env file."
            )
        if self.provider == "ollama" and not self.base_url:
            raise ValueError(
                "ai.provider is 'ollama' but ai.base_url is empty. "
                "Set it to your Ollama server, e.g. http://localhost:11434"
            )
        return self

    def resolved_base_url(self) -> str:
        """Return the endpoint to call, filling in the provider default."""
        if self.base_url:
            return self.base_url.rstrip("/")
        return "https://api.openai.com/v1"


class BrowserSettings(BaseModel):
    """Playwright configuration."""

    engine: str = "chromium"
    headless: bool = False
    slow_mo_ms: int = Field(default=0, ge=0)
    default_timeout_ms: int = Field(default=30_000, gt=0)
    navigation_timeout_ms: int = Field(default=60_000, gt=0)
    user_data_dir: str = "data/browser-profile"
    screenshot_on_error: bool = True
    max_retries: int = Field(default=3, ge=0, le=10)
    retry_backoff_seconds: float = Field(default=2.0, ge=0)

    @field_validator("engine")
    @classmethod
    def _validate_engine(cls, value: str) -> str:
        """Reject unsupported browser engines at load time."""
        allowed = {"chromium", "firefox", "webkit"}
        engine = value.strip().lower()
        if engine not in allowed:
            raise ValueError(f"engine must be one of {sorted(allowed)}, got {value!r}")
        return engine


class DocumentSettings(BaseModel):
    """Where the master resume lives and where output is written."""

    master_resume: str = "config/resume.md"
    output_dir: str = "data/generated"


class DatabaseSettings(BaseModel):
    """SQLite location."""

    path: str = "data/omen.db"


class LoggingSettings(BaseModel):
    """Log sinks and verbosity."""

    level: str = "INFO"
    console: bool = True
    file: str | None = "data/logs/omen.jsonl"

    @field_validator("level")
    @classmethod
    def _validate_level(cls, value: str) -> str:
        """Reject unknown log levels at load time."""
        allowed = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        level = value.strip().upper()
        if level not in allowed:
            raise ValueError(f"level must be one of {sorted(allowed)}, got {value!r}")
        return level


class Settings(BaseSettings):
    """Root settings object, composed of the sections above."""

    model_config = SettingsConfigDict(
        env_prefix="OMEN_",
        env_nested_delimiter="__",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    search: SearchSettings = Field(default_factory=SearchSettings)
    application: ApplicationSettings = Field(default_factory=ApplicationSettings)
    sites: dict[str, SiteSettings] = Field(default_factory=dict)
    ai: AISettings = Field(default_factory=AISettings)
    browser: BrowserSettings = Field(default_factory=BrowserSettings)
    documents: DocumentSettings = Field(default_factory=DocumentSettings)
    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    logging: LoggingSettings = Field(default_factory=LoggingSettings)

    # Populated after construction; not sourced from YAML or env.
    paths: ProjectPaths | None = Field(default=None, exclude=True)

    @model_validator(mode="after")
    def _check_coherence(self) -> Settings:
        """Catch settings that are individually valid but jointly wrong."""
        if not self.search.work_modes:
            raise ValueError("search.work_modes must list at least one mode")
        return self

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Define source precedence, highest priority first."""
        yaml_file = settings_cls.model_config.get("yaml_file")
        sources: list[PydanticBaseSettingsSource] = [
            init_settings,
            env_settings,
            dotenv_settings,
        ]
        if yaml_file:
            sources.append(YamlConfigSettingsSource(settings_cls, yaml_file=yaml_file))
        sources.append(file_secret_settings)
        return tuple(sources)

    def site(self, slug: str) -> SiteSettings:
        """Return settings for a site, defaulting to disabled if absent.

        Args:
            slug: Site plugin slug, e.g. ``"lever"``.

        Returns:
            The configured :class:`SiteSettings`, or a disabled default.
        """
        return self.sites.get(slug.lower(), SiteSettings())

    def submit_mode_for(self, slug: str) -> SubmitMode:
        """Resolve the effective submit mode for a site.

        Per-site configuration wins; otherwise the global policy applies.

        Args:
            slug: Site plugin slug.

        Returns:
            The :class:`SubmitMode` that governs this site.
        """
        override = self.site(slug).submit_mode
        return override if override is not None else self.application.submit_mode

    def enabled_sites(self) -> list[str]:
        """Return the slugs of all enabled site plugins, sorted."""
        return sorted(slug for slug, cfg in self.sites.items() if cfg.enabled)

    @property
    def database_path(self) -> Path:
        """Absolute path to the SQLite database file."""
        return self._resolved().resolve(self.database.path)

    @property
    def log_file_path(self) -> Path | None:
        """Absolute path to the JSONL log file, or ``None`` if disabled."""
        if not self.logging.file:
            return None
        return self._resolved().resolve(self.logging.file)

    @property
    def master_resume_path(self) -> Path:
        """Absolute path to the user's master resume."""
        return self._resolved().resolve(self.documents.master_resume)

    @property
    def generated_dir(self) -> Path:
        """Absolute path to the generated-documents directory."""
        return self._resolved().resolve(self.documents.output_dir)

    def _resolved(self) -> ProjectPaths:
        """Return project paths, falling back to auto-discovery."""
        if self.paths is None:
            object.__setattr__(self, "paths", resolve_paths())
        assert self.paths is not None  # narrowed for the type checker
        return self.paths


def load_settings(
    *,
    root: Path | None = None,
    config_file: Path | None = None,
    overrides: dict[str, Any] | None = None,
) -> Settings:
    """Load and validate settings from YAML, ``.env``, and the environment.

    Args:
        root: Project root. Auto-discovered when omitted.
        config_file: Explicit YAML path. Defaults to ``<root>/config/config.yaml``.
        overrides: Values injected at highest precedence, for tests.

    Returns:
        A validated :class:`Settings` with ``paths`` populated.

    Raises:
        ConfigurationError: If the YAML is malformed or validation fails.
    """
    paths = resolve_paths(root)
    yaml_path = config_file or (paths.config_dir / "config.yaml")
    env_path = paths.root / ".env"

    class _Configured(Settings):
        model_config = SettingsConfigDict(
            env_prefix="OMEN_",
            env_nested_delimiter="__",
            env_file=str(env_path) if env_path.is_file() else None,
            env_file_encoding="utf-8",
            extra="ignore",
            case_sensitive=False,
            yaml_file=str(yaml_path) if yaml_path.is_file() else None,
        )

    try:
        settings = _Configured(**(overrides or {}))
    except Exception as exc:  # pydantic ValidationError, YAML parse errors
        raise ConfigurationError(
            "Failed to load configuration", config_file=str(yaml_path), detail=str(exc)
        ) from exc

    object.__setattr__(settings, "paths", paths)
    return settings


__all__ = [
    "AIModelRoutes",
    "AISettings",
    "ApplicationSettings",
    "BrowserSettings",
    "DatabaseSettings",
    "DocumentSettings",
    "LoggingSettings",
    "SearchSettings",
    "Settings",
    "SiteSettings",
    "load_settings",
]
