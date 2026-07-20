"""Repositories: the only layer that speaks SQL."""

from omen_jobs.storage.repositories.analyses import AnalysisRepository
from omen_jobs.storage.repositories.applications import ApplicationRepository
from omen_jobs.storage.repositories.base import BaseRepository
from omen_jobs.storage.repositories.documents import DocumentRepository
from omen_jobs.storage.repositories.jobs import JobRepository
from omen_jobs.storage.repositories.records import ActivityRepository, ErrorRepository

__all__ = [
    "ActivityRepository",
    "AnalysisRepository",
    "ApplicationRepository",
    "BaseRepository",
    "DocumentRepository",
    "ErrorRepository",
    "JobRepository",
]
