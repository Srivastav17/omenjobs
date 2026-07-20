"""Tests for configuration loading, precedence, and validation."""

from __future__ import annotations

from pathlib import Path

import pytest

from omen_jobs.config.settings import load_settings
from omen_jobs.core.exceptions import ConfigurationError
from omen_jobs.models.application import SubmitMode


def _write_config(root: Path, body: str) -> Path:
    """Write a config file into an isolated project root."""
    path = root / "config" / "config.yaml"
    path.write_text(body, encoding="utf-8")
    return path


def test_defaults_load_without_a_config_file(project_root: Path) -> None:
    """A missing config file falls back to model defaults, not a crash."""
    settings = load_settings(root=project_root)
    assert settings.application.max_per_day == 10
    assert settings.browser.engine == "chromium"


def test_yaml_values_are_applied(project_root: Path) -> None:
    """Values in YAML override model defaults."""
    _write_config(
        project_root,
        "application:\n  max_per_day: 3\nbrowser:\n  headless: true\n",
    )
    settings = load_settings(root=project_root)
    assert settings.application.max_per_day == 3
    assert settings.browser.headless is True


def test_environment_overrides_yaml(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Env vars win over YAML, using the nested delimiter."""
    _write_config(project_root, "application:\n  max_per_day: 3\n")
    monkeypatch.setenv("OMEN_APPLICATION__MAX_PER_DAY", "7")
    settings = load_settings(root=project_root)
    assert settings.application.max_per_day == 7


def test_per_site_submit_mode_overrides_global(project_root: Path) -> None:
    """A site override wins; a site without one inherits the global policy."""
    _write_config(
        project_root,
        "application:\n"
        "  submit_mode: auto_after_review\n"
        "sites:\n"
        "  linkedin:\n"
        "    enabled: true\n"
        "    submit_mode: assisted\n"
        "  lever:\n"
        "    enabled: true\n",
    )
    settings = load_settings(root=project_root)
    assert settings.submit_mode_for("linkedin") is SubmitMode.ASSISTED
    assert settings.submit_mode_for("lever") is SubmitMode.AUTO_AFTER_REVIEW


def test_unknown_site_defaults_to_disabled(project_root: Path) -> None:
    """Querying an unconfigured site is safe and yields disabled."""
    settings = load_settings(root=project_root)
    assert settings.site("workday").enabled is False


def test_enabled_sites_lists_only_enabled(project_root: Path) -> None:
    """Only sites explicitly enabled are returned."""
    _write_config(
        project_root,
        "sites:\n"
        "  lever:\n    enabled: true\n"
        "  ashby:\n    enabled: true\n"
        "  indeed:\n    enabled: false\n",
    )
    settings = load_settings(root=project_root)
    assert settings.enabled_sites() == ["ashby", "lever"]


def test_invalid_browser_engine_is_rejected(project_root: Path) -> None:
    """A bad engine fails at load time rather than mid-run."""
    _write_config(project_root, "browser:\n  engine: netscape\n")
    with pytest.raises(ConfigurationError):
        load_settings(root=project_root)


def test_invalid_log_level_is_rejected(project_root: Path) -> None:
    """A bad log level fails at load time."""
    _write_config(project_root, "logging:\n  level: CHATTY\n")
    with pytest.raises(ConfigurationError):
        load_settings(root=project_root)


def test_out_of_range_score_is_rejected(project_root: Path) -> None:
    """A score threshold above 100 is meaningless and rejected."""
    _write_config(project_root, "application:\n  min_score_to_apply: 150\n")
    with pytest.raises(ConfigurationError):
        load_settings(root=project_root)


def test_blocked_company_matching_is_case_insensitive(project_root: Path) -> None:
    """Company block lists match regardless of scraped casing."""
    _write_config(
        project_root, "search:\n  blocked_companies: ['Evil Corp', 'Bad Inc']\n"
    )
    settings = load_settings(root=project_root)
    assert settings.search.is_blocked("EVIL CORP")
    assert settings.search.is_blocked("Evil Corp India Pvt Ltd")
    assert not settings.search.is_blocked("Good Corp")


def test_openai_provider_requires_an_api_key(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A missing key fails at startup, not on the first billed call."""
    monkeypatch.delenv("OMEN_AI__API_KEY", raising=False)
    _write_config(project_root, "ai:\n  provider: openai\n")
    with pytest.raises(ConfigurationError):
        load_settings(root=project_root)


def test_ollama_provider_needs_no_api_key(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The local provider loads without any credential."""
    monkeypatch.delenv("OMEN_AI__API_KEY", raising=False)
    _write_config(
        project_root, "ai:\n  provider: ollama\n  base_url: http://localhost:11434\n"
    )
    settings = load_settings(root=project_root)
    assert settings.ai.provider == "ollama"
    assert settings.ai.api_key is None


def test_ollama_provider_requires_a_base_url(project_root: Path) -> None:
    """Ollama with no endpoint is a misconfiguration, not a default."""
    _write_config(project_root, "ai:\n  provider: ollama\n  base_url: ''\n")
    with pytest.raises(ConfigurationError):
        load_settings(root=project_root)


def test_unknown_ai_provider_is_rejected(project_root: Path) -> None:
    """A typo in the provider name fails loudly at load time."""
    _write_config(project_root, "ai:\n  provider: openai-v2\n")
    with pytest.raises(ConfigurationError):
        load_settings(root=project_root)


def test_openai_base_url_defaults_to_the_public_endpoint(project_root: Path) -> None:
    """An empty base_url resolves to OpenAI's endpoint, not an empty string."""
    _write_config(project_root, "ai:\n  provider: openai\n  base_url: ''\n")
    settings = load_settings(root=project_root)
    assert settings.ai.resolved_base_url() == "https://api.openai.com/v1"


def test_api_key_is_not_exposed_by_repr(project_root: Path) -> None:
    """The key must not leak into logs, tracebacks, or `omen config`."""
    settings = load_settings(root=project_root)
    assert "sk-test-not-a-real-key" not in repr(settings)
    assert "sk-test-not-a-real-key" not in str(settings.ai.api_key)
    assert settings.ai.api_key is not None
    assert settings.ai.api_key.get_secret_value() == "sk-test-not-a-real-key"


def test_paths_resolve_against_project_root(project_root: Path) -> None:
    """Relative configured paths become absolute under the project root."""
    settings = load_settings(root=project_root)
    assert settings.database_path == project_root / "data" / "omen.db"
    assert settings.database_path.is_absolute()
