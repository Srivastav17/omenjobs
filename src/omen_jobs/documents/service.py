"""Document generation.

Turns a job into a tailored resume on disk: the model rewrites, the guard
verifies, the renderer writes markdown and PDF, and the repository
records a new version.

Nothing is ever overwritten. Each regeneration is a new version, because
the question "what exactly did I send this company in March" has to stay
answerable when they call in June.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from omen_jobs.ai.tailor import ResumeTailor, TailoredResume
from omen_jobs.config.profile import UserProfile
from omen_jobs.core.exceptions import OmenError
from omen_jobs.core.logging import get_logger
from omen_jobs.documents import guard, pdf, review
from omen_jobs.documents.review import ReviewReport
from omen_jobs.models.document import Document, DocumentType
from omen_jobs.models.job import Job
from omen_jobs.storage.unit_of_work import UnitOfWork

log = get_logger(__name__)

# Sections carried into every tailored resume untouched. They are facts
# about the candidate that no posting changes, and the model has no
# business rewriting a degree or a certification date - so they never go
# through it at all.
PASSTHROUGH_HEADINGS = (
    "education",
    "certification",
    "certifications",
    "awards",
    "awards & honors",
    "awards and honours",
    "publications",
    "licenses",
)


def extract_passthrough_sections(master_resume: str) -> str:
    """Pull the verbatim sections out of the master resume.

    Without this the tailored resume silently loses the candidate's
    degrees, certifications, and awards, because the model is only asked
    for a summary, roles, and skills.

    Args:
        master_resume: The master resume, as markdown.

    Returns:
        The matching ``##`` sections, joined and unchanged. Empty if the
        resume has none.
    """
    blocks: list[str] = []
    current: list[str] | None = None

    for line in master_resume.splitlines():
        if line.startswith("## "):
            if current:
                blocks.append("\n".join(current).rstrip())
            heading = line[3:].strip().lower().rstrip(":")
            current = [line] if heading in PASSTHROUGH_HEADINGS else None
        elif line.startswith("# "):
            # A new document-level heading ends any section in progress.
            if current:
                blocks.append("\n".join(current).rstrip())
            current = None
        elif current is not None:
            current.append(line)

    if current:
        blocks.append("\n".join(current).rstrip())

    return _rejoin_wrapped_bullets("\n\n".join(blocks).strip())


def _rejoin_wrapped_bullets(markdown: str) -> str:
    """Fold hard-wrapped bullet continuations back onto one line.

    A master resume wrapped at 79 columns splits long bullets across
    lines. The PDF renderer treats each line separately, so a
    continuation would render as its own unindented paragraph rather than
    flowing under its bullet.

    Args:
        markdown: A block of markdown.

    Returns:
        The same content with continuation lines merged into their bullet.
    """
    out: list[str] = []
    for line in markdown.splitlines():
        is_continuation = (
            line.startswith((" ", "\t"))
            and line.strip()
            and out
            and out[-1].lstrip().startswith("- ")
        )
        if is_continuation:
            out[-1] = f"{out[-1].rstrip()} {line.strip()}"
        else:
            out.append(line)
    return "\n".join(out)


@dataclass(slots=True)
class GeneratedResume:
    """One tailored resume and everything known about it.

    Args:
        job: The job it was tailored for.
        tailored: The structured tailoring result.
        record: The stored :class:`Document` row.
        markdown_path: Where the markdown was written.
        pdf_path: Where the PDF was written, if rendering succeeded.
        report: What the fabrication guard found.
    """

    job: Job
    tailored: TailoredResume
    record: Document
    markdown_path: Path
    pdf_path: Path | None
    report: guard.GuardReport
    review: ReviewReport = field(default_factory=ReviewReport)

    @property
    def is_clean(self) -> bool:
        """Whether the guard found nothing to flag."""
        return self.report.is_clean

    @property
    def is_ready_to_send(self) -> bool:
        """Whether both the guard and the review are satisfied.

        This is the question that matters before an application: clean of
        fabrication *and* free of blocking review findings.
        """
        return self.report.is_clean and self.review.is_ready


class DocumentService:
    """Generates and stores tailored resumes.

    Args:
        uow: Unit of work owning the document repository.
        tailor: The configured resume tailor.
        master_resume: The master resume, as markdown.
        profile: The user profile, for the name and contact line.
        output_dir: Directory generated files are written under.
    """

    def __init__(
        self,
        uow: UnitOfWork,
        tailor: ResumeTailor,
        *,
        master_resume: str,
        profile: UserProfile,
        output_dir: Path,
        reviewer: Any = None,
    ) -> None:
        self._uow = uow
        self._tailor = tailor
        self._master = master_resume
        self._profile = profile
        self._output_dir = output_dir
        self._reviewer = reviewer

    async def generate(self, job: Job) -> GeneratedResume:
        """Tailor, verify, render, and store a resume for one job.

        A resume that fails the fabrication guard is still written, but
        flagged. Deleting it would hide the evidence; the caller is
        expected to surface the problems and let the user decide.

        Args:
            job: The target posting.

        Returns:
            A :class:`GeneratedResume`.

        Raises:
            AIError: If tailoring fails.
            OmenError: If the files cannot be written.
        """
        tailored = await self._tailor.tailor(job)
        report = guard.check(self._master, tailored)

        markdown = tailored.to_markdown(
            name=self._profile.personal.full_name,
            contact=self._contact_line(),
            passthrough=extract_passthrough_sections(self._master),
        )

        # The pre-application review runs on the rendered document, since
        # that is what an employer actually receives - a section lost in
        # rendering would pass a check made against the structured object.
        review_report = review.review_structure(
            master_resume=self._master,
            tailored=tailored,
            rendered_markdown=markdown,
            profile=self._profile,
            job=job,
        )

        if self._reviewer is not None:
            try:
                findings, overall = await self._reviewer.review(
                    job=job, rendered_markdown=markdown
                )
                review_report.findings.extend(findings)
                review_report.overall = overall
            except OmenError as exc:
                # The structural review already ran and is the half that
                # catches missing facts. Losing the editorial pass should
                # not discard a usable resume.
                log.warning("documents.review_failed", job_id=job.id, error=str(exc))

        version = self._uow.documents.next_version(job.id, DocumentType.RESUME)
        stem = self._filename_stem(job, version)

        markdown_path = self._output_dir / f"{stem}.md"
        markdown_path.parent.mkdir(parents=True, exist_ok=True)
        markdown_path.write_text(markdown, encoding="utf-8")

        pdf_path: Path | None = self._output_dir / f"{stem}.pdf"
        try:
            pdf.render_markdown(markdown, pdf_path)  # type: ignore[arg-type]
        except Exception as exc:
            # The markdown is the real artefact; a PDF failure should not
            # discard a good tailoring result.
            log.warning("documents.pdf_failed", job_id=job.id, error=str(exc))
            pdf_path = None

        record = self._uow.documents.create(
            Document(
                job_id=job.id,
                document_type=DocumentType.RESUME,
                version=version,
                path=pdf_path or markdown_path,
                content_hash=Document.hash_content(markdown),
                model_name=tailored.model_name,
                source_hash=Document.hash_content(self._master),
            )
        )

        log.info(
            "documents.generated",
            job_id=job.id,
            version=version,
            clean=report.is_clean,
            problems=len(report.problems),
        )

        return GeneratedResume(
            job=job,
            tailored=tailored,
            record=record,
            markdown_path=markdown_path,
            pdf_path=pdf_path,
            report=report,
            review=review_report,
        )

    async def close(self) -> None:
        """Release the underlying AI clients."""
        await self._tailor.close()
        if self._reviewer is not None:
            await self._reviewer.close()

    def _contact_line(self) -> str:
        """Build the one-line contact header."""
        personal = self._profile.personal
        parts = [
            f"{personal.address.city}, {personal.address.country}".strip(", "),
            personal.email,
            personal.phone,
        ]
        link = self._profile.links.linkedin
        if link:
            parts.append(link.replace("https://www.", "").replace("https://", ""))
        return " · ".join(p for p in parts if p)

    @staticmethod
    def _filename_stem(job: Job, version: int) -> str:
        """Build a filesystem-safe, human-readable filename stem.

        Named for the company and role rather than a job id, because the
        person attaching this to an email needs to recognise it.
        """
        def slug(value: str, limit: int) -> str:
            cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", value).strip("-").lower()
            return cleaned[:limit].strip("-") or "role"

        return f"resume-{slug(job.company, 24)}-{slug(job.title, 40)}-v{version}"


__all__ = ["DocumentService", "GeneratedResume"]
