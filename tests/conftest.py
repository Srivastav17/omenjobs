"""Shared pytest fixtures.

Every test runs against an in-memory database and a tmp_path project root,
so the suite never touches real data and needs no network.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from omen_jobs.config.profile import UserProfile
from omen_jobs.config.settings import Settings, load_settings
from omen_jobs.models.job import Job, JobStatus, WorkMode
from omen_jobs.storage.database import Database
from omen_jobs.storage.unit_of_work import UnitOfWork


@pytest.fixture(autouse=True)
def _ai_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Supply a dummy AI key so settings validation passes everywhere.

    The default provider is ``openai``, which refuses to load without a
    key. Tests that assert on that refusal delete the variable themselves.
    No network call is ever made with it.
    """
    monkeypatch.setenv("OMEN_AI__API_KEY", "sk-test-not-a-real-key")


@pytest.fixture
def database() -> Iterator[Database]:
    """An in-memory database with all migrations applied."""
    db = Database(":memory:")
    db.connect()
    db.migrate()
    yield db
    db.close()


@pytest.fixture
def uow(database: Database) -> UnitOfWork:
    """A unit of work backed by the in-memory database."""
    return UnitOfWork(database)


@pytest.fixture
def project_root(tmp_path: Path) -> Path:
    """An isolated project root containing a minimal config tree."""
    (tmp_path / "pyproject.toml").write_text("[project]\nname='test'\n", encoding="utf-8")
    (tmp_path / "config").mkdir()
    return tmp_path


@pytest.fixture
def settings(project_root: Path) -> Settings:
    """Settings loaded from defaults against the isolated root."""
    return load_settings(root=project_root)


@pytest.fixture
def sample_job() -> Job:
    """A representative job posting."""
    return Job(
        site="lever",
        external_id="abc-123",
        title="Senior Python Engineer",
        company="Acme Corp",
        location="Bengaluru, India",
        url="https://jobs.lever.co/acme/abc-123",
        description="We are looking for a Python engineer. " * 10,
        work_mode=WorkMode.REMOTE,
        status=JobStatus.EXTRACTED,
    )


@pytest.fixture
def sample_profile() -> UserProfile:
    """A minimal but valid user profile."""
    return UserProfile.model_validate(
        {
            "personal": {
                "full_name": "Test User",
                "email": "test@example.com",
                "phone": "+91 90000 00000",
                "address": {"city": "Bengaluru", "country": "India"},
            },
            "skills": ["Python", "SQL", "python"],
            "experience": [
                {
                    "company": "Acme",
                    "title": "Engineer",
                    "start_date": "2022-01",
                    "is_current": True,
                    "highlights": ["Built a thing", "Fixed another thing"],
                }
            ],
            "preferences": {"years_of_experience": 3, "notice_period_days": 30},
        }
    )
