"""Application context - the composition root.

One place assembles settings, logging, storage, and services. Everything
else receives what it needs rather than constructing it, which is what
keeps the layers independently testable.
"""

from __future__ import annotations

from functools import cached_property
from typing import Any
from pathlib import Path

from omen_jobs.ai.analyzer import JobAnalyzer
from omen_jobs.ai.client import AIClient
from omen_jobs.ai.reviewer import ResumeReviewer
from omen_jobs.ai.tailor import ResumeTailor
from omen_jobs.analysis import AnalysisService
from omen_jobs.browser.session import SessionStore
from omen_jobs.config.profile import UserProfile, load_profile
from omen_jobs.config.settings import Settings, load_settings
from omen_jobs.core.exceptions import ConfigurationError
from omen_jobs.documents.service import DocumentService
from omen_jobs.core.logging import configure_logging, get_logger
from omen_jobs.core.paths import ProjectPaths, resolve_paths
from omen_jobs.search import SearchService
from omen_jobs.sites.base import SearchCriteria
from omen_jobs.sites.registry import build_enabled_plugins
from omen_jobs.storage.unit_of_work import UnitOfWork
from omen_jobs.tracker.dashboard import TrackerService

log = get_logger(__name__)


class AppContext:
    """Wires the application together and owns shared resources.

    Args:
        settings: Loaded settings.
        paths: Resolved filesystem layout.
        uow: Unit of work. Constructed lazily from settings when omitted,
            which is the injection seam tests use.
    """

    def __init__(
        self,
        settings: Settings,
        paths: ProjectPaths,
        uow: UnitOfWork | None = None,
    ) -> None:
        self._settings = settings
        self._paths = paths
        self._uow = uow

    @classmethod
    def create(
        cls,
        *,
        root: Path | None = None,
        config_file: Path | None = None,
        setup_logging: bool = True,
    ) -> AppContext:
        """Build a fully initialised context.

        Creates runtime directories, loads and validates configuration, and
        configures logging.

        Args:
            root: Project root. Auto-discovered when omitted.
            config_file: Explicit config YAML path.
            setup_logging: Whether to configure logging sinks.

        Returns:
            A ready :class:`AppContext`.

        Raises:
            ConfigurationError: If configuration is missing or invalid.
        """
        paths = resolve_paths(root)
        paths.ensure()
        settings = load_settings(root=root, config_file=config_file)

        if setup_logging:
            configure_logging(
                level=settings.logging.level,
                log_file=settings.log_file_path,
                console=settings.logging.console,
            )
            log.debug("context.created", root=str(paths.root))

        return cls(settings=settings, paths=paths)

    @property
    def settings(self) -> Settings:
        """The validated application settings."""
        return self._settings

    @property
    def paths(self) -> ProjectPaths:
        """The resolved filesystem layout."""
        return self._paths

    @cached_property
    def uow(self) -> UnitOfWork:
        """The unit of work, opening and migrating the database on first use."""
        if self._uow is not None:
            return self._uow
        return UnitOfWork.from_path(self._settings.database_path, migrate=True)

    @cached_property
    def tracker(self) -> TrackerService:
        """The tracker service, configured with the current limits."""
        return TrackerService(
            self.uow,
            daily_limit=self._settings.application.max_per_day,
            high_match_threshold=self._settings.application.min_score_to_apply,
        )

    @cached_property
    def sessions(self) -> SessionStore:
        """The store holding saved browser logins, one file per site."""
        return SessionStore(self._paths.sessions_dir)

    def search_service(self) -> SearchService:
        """Build a search service over every enabled, implemented site.

        Returns:
            A :class:`SearchService`. The caller owns it and should
            ``await`` its ``close()`` when finished.
        """
        return SearchService(self.uow, build_enabled_plugins(self._settings))

    def search_criteria(self) -> SearchCriteria:
        """Build search criteria from the configured search settings."""
        return SearchCriteria.from_settings(self._settings.search)

    def master_resume(self) -> str:
        """Read the master resume.

        Returns:
            The resume as markdown.

        Raises:
            ConfigurationError: If the file is missing or empty. Scoring
                without a resume would produce confident nonsense, so this
                fails rather than proceeding with a blank one.
        """
        path = self._settings.master_resume_path
        if not path.is_file():
            raise ConfigurationError(
                "No master resume found. Put your resume there, or point "
                "documents.master_resume at it in config/config.yaml.",
                path=str(path),
            )
        text = path.read_text(encoding="utf-8").strip()
        if not text:
            raise ConfigurationError("The master resume is empty", path=str(path))
        return text

    def analysis_service(self, *, threshold: float | None = None) -> AnalysisService:
        """Build the analysis service.

        Args:
            threshold: Override the configured application threshold.

        Returns:
            An :class:`AnalysisService`. The caller owns the underlying
            client and should close it when finished.

        Raises:
            ConfigurationError: If the resume or profile is unusable.
        """
        client = AIClient.from_settings(self._settings.ai)
        analyzer = JobAnalyzer(
            client,
            model=self._settings.ai.models.analysis,
            resume=self.master_resume(),
            profile=self.profile if self.has_profile() else None,
        )
        return AnalysisService(
            self.uow,
            analyzer,
            threshold=(
                threshold
                if threshold is not None
                else self._settings.application.min_score_to_apply
            ),
        )

    def form_answerer(self) -> Any:
        """Build the resume-backed answerer used by the extension API."""
        from omen_jobs.ai.answerer import FormAnswerer

        prefs = self.profile.preferences
        return FormAnswerer(
            AIClient.from_settings(self._settings.ai),
            model=self._settings.ai.models.analysis,
            resume=self.master_resume(),
            profile_facts={
                "Notice period": f"{prefs.notice_period_days} days",
                "Work authorisation": prefs.work_authorization or "not stated",
                "Years of experience": f"{prefs.years_of_experience:g}",
                "Preferred locations": ", ".join(prefs.preferred_locations),
            },
        )

    def apply_service(self) -> Any:
        """Build the apply service, with resume-backed question answering.

        The answerer is what lets a form question with no profile field -
        "do you have hands-on experience with X?" - be answered from the
        resume where it is evidenced, and surfaced to the user where it is
        not.

        Returns:
            An :class:`ApplyService`.
        """
        from omen_jobs.ai.answerer import FormAnswerer
        from omen_jobs.apply import ApplyService

        prefs = self.profile.preferences
        answerer = FormAnswerer(
            AIClient.from_settings(self._settings.ai),
            model=self._settings.ai.models.analysis,
            resume=self.master_resume(),
            profile_facts={
                "Notice period": f"{prefs.notice_period_days} days",
                "Work authorisation": prefs.work_authorization or "not stated",
                "Needs visa sponsorship": "No" if not prefs.requires_visa_sponsorship else "Yes",
                "Years of experience": f"{prefs.years_of_experience:g}",
                "Willing to relocate": "Yes" if prefs.willing_to_relocate else "No",
                "Preferred locations": ", ".join(prefs.preferred_locations),
            },
        )
        return ApplyService(
            self.uow, self.tracker, self.profile, self._settings, answerer=answerer
        )

    def document_service(self) -> DocumentService:
        """Build the tailored-resume generator.

        Returns:
            A :class:`DocumentService`. The caller owns the underlying
            client and should close it when finished.

        Raises:
            ConfigurationError: If the resume or profile is unusable. Both
                are required: a tailored resume needs source material and
                a name to put at the top.
        """
        resume = self.master_resume()
        if not self.has_profile():
            raise ConfigurationError(
                "A user profile is required to tailor resumes. Copy "
                "config/profile.example.yaml to config/profile.yaml and fill it in."
            )
        client = AIClient.from_settings(self._settings.ai)
        # A separate client for the reviewer: the two run in sequence and
        # sharing one would mean the tailor's close() kills the reviewer.
        reviewer = ResumeReviewer(
            AIClient.from_settings(self._settings.ai),
            model=self._settings.ai.models.analysis,
            master_resume=resume,
        )
        return DocumentService(
            self.uow,
            ResumeTailor(
                client,
                model=self._settings.ai.models.generation,
                master_resume=resume,
            ),
            reviewer=reviewer,
            master_resume=resume,
            profile=self.profile,
            output_dir=self._settings.generated_dir,
        )

    @cached_property
    def profile(self) -> UserProfile:
        """The user profile, loaded on first access.

        Raises:
            ConfigurationError: If ``config/profile.yaml`` is missing or invalid.
        """
        return load_profile(root=self._paths.root)

    def has_profile(self) -> bool:
        """Whether a user profile file exists, without validating it."""
        return (self._paths.config_dir / "profile.yaml").is_file()

    def close(self) -> None:
        """Release owned resources."""
        if "uow" in self.__dict__:
            self.uow.close()

    def __enter__(self) -> AppContext:
        """Enter a context manager."""
        return self

    def __exit__(self, *exc_info: object) -> None:
        """Exit the context manager, releasing resources."""
        self.close()


__all__ = ["AppContext"]
