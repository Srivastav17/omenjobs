"""Resume tailoring.

Rewrites the master resume for one specific job: a summary aimed at that
role, bullets selected and reordered so the relevant work leads, and
skills ranked by what the posting actually asks for.

The hard constraint is that nothing may be invented. A resume that claims
experience the candidate cannot defend in an interview is worse than no
resume at all - it wastes their time and burns the relationship with that
employer. The prompt forbids invention, the schema keeps structure fixed,
and :mod:`omen_jobs.documents.guard` verifies the output afterwards
rather than trusting the model to have complied.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from omen_jobs.ai.client import AIClient
from omen_jobs.core.exceptions import AIError
from omen_jobs.core.logging import get_logger
from omen_jobs.models.job import Job

log = get_logger(__name__)

MAX_DESCRIPTION_CHARS = 6000
MAX_RESUME_CHARS = 10000

SYSTEM_PROMPT = """\
You tailor an existing resume to one specific job posting. You are an \
editor, not an author.

ABSOLUTE RULES - breaking any of these makes the output unusable:
1. Never invent experience, skills, employers, titles, dates, or metrics. \
   If it is not in the master resume, it does not go in the output.
2. Never change a number. If the master says 43%, the output says 43%, \
   not 45% and not "over 40%".
3. Never change an employer name, job title, or date range.
4. Every bullet you produce must correspond to a bullet in the master \
   resume. You may re-word it to use the posting's vocabulary, shorten \
   it, or lead with a different clause - but the underlying claim must \
   be the same claim.
5. You may DROP bullets that are irrelevant to this posting. That is the \
   main lever you have. Prefer dropping weak material over padding.

What you SHOULD do:
- Rewrite the summary to speak to this specific role, using only facts \
  already evidenced in the master resume.
- Reorder roles' bullets so the most relevant to this posting come first.
- Reorder and filter the skills list to lead with what the posting asks \
  for. Do not add skills that are absent from the master.
- Mirror the posting's terminology where the master resume describes the \
  same thing in different words (e.g. master says "GTM strategy", the \
  posting says "go-to-market" - either is fine, pick theirs).

Keep every role from the master resume, in the same order, with the same \
company, title, and dates. Only the bullets within them change.
"""

TAILOR_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["summary", "roles", "skills", "tailoring_notes"],
    "properties": {
        "summary": {
            "type": "string",
            "description": "3-5 sentence summary aimed at this posting. Facts only.",
        },
        "roles": {
            "type": "array",
            "description": "Every role from the master resume, same order.",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["company", "title", "dates", "bullets"],
                "properties": {
                    "company": {"type": "string"},
                    "title": {"type": "string"},
                    "dates": {"type": "string"},
                    "bullets": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Selected and reordered. Never invented.",
                    },
                },
            },
        },
        "skills": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Filtered and ranked for this posting.",
        },
        "tailoring_notes": {
            "type": "array",
            "items": {"type": "string"},
            "description": "What you changed and why, for the candidate to review.",
        },
    },
}


class TailoredRole(BaseModel):
    """One employment entry in a tailored resume."""

    company: str = ""
    title: str = ""
    dates: str = ""
    bullets: list[str] = Field(default_factory=list)


class TailoredResume(BaseModel):
    """A resume rewritten for one specific posting."""

    summary: str = ""
    roles: list[TailoredRole] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    tailoring_notes: list[str] = Field(default_factory=list)
    model_name: str = ""

    def to_markdown(
        self, *, name: str, contact: str, passthrough: str = ""
    ) -> str:
        """Render as markdown, the canonical stored form.

        Args:
            name: The candidate's full name.
            contact: One-line contact string.
            passthrough: Sections copied verbatim from the master resume -
                education, certifications, awards. These are never sent
                through the model, so they cannot be altered or dropped.

        Returns:
            The resume as markdown.
        """
        lines = [f"# {name}", "", contact, "", "## Summary", "", self.summary, ""]

        if self.roles:
            lines += ["## Experience", ""]
            for role in self.roles:
                lines.append(f"### {role.title}")
                lines.append(f"**{role.company}** · {role.dates}")
                lines.append("")
                lines += [f"- {bullet}" for bullet in role.bullets]
                lines.append("")

        # Education and credentials go above skills, matching the master
        # resume's order, and are inserted verbatim.
        if passthrough.strip():
            lines += [passthrough.strip(), ""]

        if self.skills:
            lines += ["## Skills", "", ", ".join(self.skills), ""]

        return "\n".join(lines).strip() + "\n"


class ResumeTailor:
    """Produces a job-specific version of the master resume.

    Args:
        client: The LLM client.
        model: Model identifier for generation-tier work.
        master_resume: The candidate's full resume, as markdown.
    """

    def __init__(self, client: AIClient, *, model: str, master_resume: str) -> None:
        self._client = client
        self._model = model
        self._master = master_resume

    async def tailor(self, job: Job) -> TailoredResume:
        """Tailor the master resume to one job.

        Args:
            job: The target posting. Must have a description.

        Returns:
            A :class:`TailoredResume`.

        Raises:
            AIError: If the model call fails or returns unusable output.
        """
        if not job.has_description():
            raise AIError(
                "Job has no description to tailor against",
                job_id=job.id,
                title=job.title,
            )

        reply = await self._client.complete_json(
            model=self._model,
            system=SYSTEM_PROMPT,
            user=self._build_prompt(job),
            schema=TAILOR_SCHEMA,
        )

        roles = [
            TailoredRole(
                company=str(entry.get("company", "")).strip(),
                title=str(entry.get("title", "")).strip(),
                dates=str(entry.get("dates", "")).strip(),
                bullets=[
                    str(b).strip()
                    for b in (entry.get("bullets") or [])
                    if str(b).strip()
                ],
            )
            for entry in (reply.get("roles") or [])
            if isinstance(entry, dict)
        ]

        if not roles:
            raise AIError(
                "Tailored resume had no roles; refusing to produce an empty resume",
                job_id=job.id,
            )

        return TailoredResume(
            summary=str(reply.get("summary", "")).strip(),
            roles=roles,
            skills=[str(s).strip() for s in (reply.get("skills") or []) if str(s).strip()],
            tailoring_notes=[
                str(n).strip()
                for n in (reply.get("tailoring_notes") or [])
                if str(n).strip()
            ],
            model_name=self._model,
        )

    async def close(self) -> None:
        """Release the underlying AI client."""
        await self._client.close()

    def _build_prompt(self, job: Job) -> str:
        """Assemble the user message for one job."""
        return "\n".join(
            [
                "=== MASTER RESUME (the only source of truth) ===",
                self._master[:MAX_RESUME_CHARS],
                "",
                "=== TARGET POSTING ===",
                f"Title: {job.title}",
                f"Company: {job.company}",
                f"Location: {job.location or 'not stated'}",
                "",
                job.description[:MAX_DESCRIPTION_CHARS],
                "",
                "Tailor the master resume to this posting, obeying every rule.",
            ]
        )


__all__ = ["TAILOR_SCHEMA", "ResumeTailor", "TailoredResume", "TailoredRole"]
