"""Domain models shared by every layer of the application.

These are plain Pydantic models with no persistence concerns. Repositories
translate them to and from SQLite rows, which keeps storage swappable and
keeps the models usable in tests without a database.
"""

from omen_jobs.models.analysis import JobAnalysis, Recommendation
from omen_jobs.models.application import Application, ApplicationStatus, SubmitMode
from omen_jobs.models.document import Document, DocumentType
from omen_jobs.models.job import Job, JobStatus, WorkMode
from omen_jobs.models.records import ActivityLog, ErrorRecord

__all__ = [
    "ActivityLog",
    "Application",
    "ApplicationStatus",
    "Document",
    "DocumentType",
    "ErrorRecord",
    "Job",
    "JobAnalysis",
    "JobStatus",
    "Recommendation",
    "SubmitMode",
    "WorkMode",
]
