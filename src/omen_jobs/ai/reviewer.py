"""Editorial resume review.

The judgement half of the pre-application check. Structural rules in
:mod:`omen_jobs.documents.review` catch missing facts; this catches
missing *point* - a summary that does not speak to the role, relevant
experience buried under generic bullets, an emphasis that would lose a
recruiter in the first six seconds.

The model sees three things: the master resume, the job description, and
the tailored resume produced from them. That context is what lets it say
"you dropped the only bullet evidencing hands-on AI building, and this
posting is about hands-on AI building" - which no rule could.
"""

from __future__ import annotations

from typing import Any

from omen_jobs.ai.client import AIClient
from omen_jobs.core.exceptions import AIError
from omen_jobs.core.logging import get_logger
from omen_jobs.documents.review import ReviewFinding, Severity

log = get_logger(__name__)

MAX_CHARS = 6000

SYSTEM_PROMPT = """\
You review a tailored resume immediately before it is sent to a specific \
employer. You are the last check. Be direct and specific.

You are given the candidate's master resume, the job posting, and the \
tailored resume built from them.

Report only problems that would cost the candidate this application. For \
each, say what is wrong and what to do about it. Judge:

1. Does the summary speak to THIS role, or is it generic? A summary that \
   would fit any product job is a wasted opening.
2. Is the candidate's most relevant evidence present and prominent? \
   Tailoring drops bullets; flag it when something the posting \
   specifically asks about was dropped while weaker material was kept.
3. Does the resume use the posting's vocabulary where the candidate's \
   experience genuinely matches it?
4. Is anything claimed that the master resume does not evidence? This is \
   the most serious problem you can find - report it as blocking.
5. Is the ordering right - does the reader hit the relevant work in the \
   first third of the page?

Severity:
- blocking: unsendable. Fabrication, or a gap that guarantees rejection.
- warning: a real cost to the candidate's chances.
- suggestion: a genuine improvement, not a defect.

Do not invent problems to seem thorough. An empty findings list is a \
valid and useful answer. Do not comment on formatting, fonts, or layout.
"""

REVIEW_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["findings", "overall"],
    "properties": {
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["severity", "category", "message", "fix"],
                "properties": {
                    "severity": {
                        "type": "string",
                        "enum": ["blocking", "warning", "suggestion"],
                    },
                    "category": {
                        "type": "string",
                        "description": "summary | experience | skills | fabrication | ordering",
                    },
                    "message": {"type": "string", "description": "What is wrong."},
                    "fix": {"type": "string", "description": "What to do about it."},
                },
            },
        },
        "overall": {
            "type": "string",
            "description": "One sentence: is this ready to send, and why.",
        },
    },
}


class ResumeReviewer:
    """Asks the model to review a tailored resume before it is sent.

    Args:
        client: The LLM client.
        model: Model identifier for analysis-tier work.
        master_resume: The candidate's master resume, as markdown.
    """

    def __init__(self, client: AIClient, *, model: str, master_resume: str) -> None:
        self._client = client
        self._model = model
        self._master = master_resume

    async def review(self, *, job: Any, rendered_markdown: str) -> tuple[list[ReviewFinding], str]:
        """Review one tailored resume against its posting.

        Args:
            job: The target posting.
            rendered_markdown: The tailored resume as it will be sent.

        Returns:
            The findings, and a one-sentence overall verdict.

        Raises:
            AIError: If the model call fails or returns unusable output.
        """
        prompt = "\n".join(
            [
                "=== MASTER RESUME ===",
                self._master[:MAX_CHARS],
                "",
                "=== JOB POSTING ===",
                f"Title: {getattr(job, 'title', '')}",
                f"Company: {getattr(job, 'company', '')}",
                "",
                (getattr(job, "description", "") or "")[:MAX_CHARS],
                "",
                "=== TAILORED RESUME (about to be sent) ===",
                rendered_markdown[:MAX_CHARS],
            ]
        )

        reply = await self._client.complete_json(
            model=self._model,
            system=SYSTEM_PROMPT,
            user=prompt,
            schema=REVIEW_SCHEMA,
        )

        findings: list[ReviewFinding] = []
        for entry in reply.get("findings") or []:
            if not isinstance(entry, dict):
                continue
            try:
                severity = Severity(str(entry.get("severity", "")).lower())
            except ValueError:
                # An unrecognised severity is treated as a warning rather
                # than dropped: losing a real finding is worse than
                # showing one at the wrong level.
                severity = Severity.WARNING
            message = str(entry.get("message", "")).strip()
            if not message:
                continue
            findings.append(
                ReviewFinding(
                    severity=severity,
                    category=str(entry.get("category", "editorial")).strip() or "editorial",
                    message=message,
                    fix=str(entry.get("fix", "")).strip(),
                )
            )

        overall = str(reply.get("overall", "")).strip()
        log.info("review.editorial", findings=len(findings))
        return findings, overall

    async def close(self) -> None:
        """Release the underlying AI client."""
        await self._client.close()


__all__ = ["REVIEW_SCHEMA", "ResumeReviewer"]
