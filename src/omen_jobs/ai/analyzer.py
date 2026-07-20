"""Job-match analysis.

Compares a job description against the user's resume and profile and
produces a structured :class:`JobAnalysis`: a score, a recommendation, and
the reasoning behind both.

The prompt is written to resist the failure mode that makes this kind of
tool useless - a model that flatters the user and scores everything 85.
It is told to justify gaps explicitly, and the schema forces it to name
weaknesses and missing skills rather than leaving them implicit.
"""

from __future__ import annotations

import asyncio
from typing import Any

from omen_jobs.ai.client import AIClient
from omen_jobs.config.profile import UserProfile
from omen_jobs.core.exceptions import AIError
from omen_jobs.core.logging import get_logger
from omen_jobs.models.analysis import JobAnalysis, Recommendation
from omen_jobs.models.job import Job

log = get_logger(__name__)

# Descriptions run long and the tail is usually boilerplate - benefits,
# EEO statements, office perks. Truncating keeps cost predictable without
# losing the requirements, which lead.
MAX_DESCRIPTION_CHARS = 6000
MAX_RESUME_CHARS = 8000

SYSTEM_PROMPT = """\
You are a blunt, experienced technical recruiter assessing whether one \
specific candidate should apply to one specific job.

Score honestly. A score is only useful if it discriminates: most \
candidate/job pairs are mediocre fits and should land between 40 and 70. \
Reserve 85+ for a genuinely strong match where the candidate clearly \
clears the bar, and go below 40 when the role is a different discipline, \
a different seniority, or requires experience the candidate plainly \
lacks.

Judge against these, in order of weight:
1. Does the candidate's actual experience match what the role requires?
2. Is the seniority right? Both under- and over-qualification matter; a \
   candidate with far more experience than the role needs is a poor fit \
   and should be scored as one.
3. Is the domain relevant, or is it a plausible adjacent move?
4. Are the hard requirements met (location, work authorisation, specific \
   technical skills)?

Rules:
- Never invent experience the candidate does not have. If the resume \
  does not evidence something, treat it as absent.
- Name concrete weaknesses. "Could be stronger" is useless; "no stated \
  experience with payments compliance" is useful.
- matched_keywords must quote terms that appear in BOTH the resume and \
  the job description.
- Write summary as direct advice to the candidate, second person, three \
  sentences at most.
"""

# Strict JSON Schema. Every property must be required and additional
# properties disallowed, which is what OpenAI's strict mode demands.
ANALYSIS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "score",
        "recommendation",
        "summary",
        "strengths",
        "weaknesses",
        "missing_skills",
        "matched_keywords",
    ],
    "properties": {
        "score": {
            "type": "number",
            "description": "Overall match, 0-100. Be discriminating.",
        },
        "recommendation": {
            "type": "string",
            "enum": ["strong_apply", "apply", "stretch", "skip"],
        },
        "summary": {
            "type": "string",
            "description": "Direct advice to the candidate, max 3 sentences.",
        },
        "strengths": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Concrete reasons this candidate fits.",
        },
        "weaknesses": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Concrete gaps. Do not soften these.",
        },
        "missing_skills": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Required skills absent from the resume.",
        },
        "matched_keywords": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Terms present in both resume and description.",
        },
    },
}


class JobAnalyzer:
    """Scores jobs against a resume using the configured model.

    Args:
        client: The LLM client.
        model: Model identifier for analysis-tier work.
        resume: The user's master resume, as markdown.
        profile: The structured user profile.
        max_concurrent: How many jobs to analyse at once.
    """

    def __init__(
        self,
        client: AIClient,
        *,
        model: str,
        resume: str,
        profile: UserProfile | None = None,
        max_concurrent: int = 4,
    ) -> None:
        self._client = client
        self._model = model
        self._resume = resume
        self._profile = profile
        self._max_concurrent = max(1, max_concurrent)

    async def analyze(self, job: Job) -> JobAnalysis:
        """Analyse a single job.

        Args:
            job: The job to score. Must have a description.

        Returns:
            A populated :class:`JobAnalysis`.

        Raises:
            AIError: If the model call fails or returns unusable output.
        """
        if not job.has_description():
            raise AIError(
                "Job has no description to analyse",
                job_id=job.id,
                title=job.title,
            )

        reply = await self._client.complete_json(
            model=self._model,
            system=SYSTEM_PROMPT,
            user=self._build_prompt(job),
            schema=ANALYSIS_SCHEMA,
        )

        return self._to_analysis(reply, job)

    async def analyze_many(self, jobs: list[Job]) -> list[tuple[Job, JobAnalysis | None]]:
        """Analyse several jobs concurrently.

        A job that fails yields ``None`` rather than aborting the batch:
        one malformed description should not cost the other nineteen
        analyses, which have already been paid for.

        Args:
            jobs: The jobs to score.

        Returns:
            Pairs of job and analysis, in the input order.
        """
        semaphore = asyncio.Semaphore(self._max_concurrent)

        async def run(job: Job) -> tuple[Job, JobAnalysis | None]:
            async with semaphore:
                try:
                    return job, await self.analyze(job)
                except AIError as exc:
                    log.warning(
                        "analyze.failed", job_id=job.id, title=job.title, error=str(exc)
                    )
                    return job, None

        return list(await asyncio.gather(*(run(job) for job in jobs)))

    async def close(self) -> None:
        """Release the underlying AI client."""
        await self._client.close()

    def _build_prompt(self, job: Job) -> str:
        """Assemble the user message for one job."""
        parts = [
            "=== CANDIDATE RESUME ===",
            self._resume[:MAX_RESUME_CHARS],
        ]

        if self._profile is not None:
            prefs = self._profile.preferences
            parts += [
                "",
                "=== CANDIDATE CONSTRAINTS ===",
                f"Based in: {self._profile.personal.address.city}, "
                f"{self._profile.personal.address.country}",
                f"Total experience: {prefs.years_of_experience} years",
                f"Work authorisation: {prefs.work_authorization or 'not stated'}",
                f"Needs visa sponsorship: {prefs.requires_visa_sponsorship}",
                f"Open to: {', '.join(prefs.preferred_locations) or 'not stated'}",
                f"Willing to relocate: {prefs.willing_to_relocate}",
            ]

        parts += [
            "",
            "=== JOB POSTING ===",
            f"Title: {job.title}",
            f"Company: {job.company}",
            f"Location: {job.location or 'not stated'}",
            f"Work mode: {job.work_mode.value}",
        ]
        if job.salary_min or job.salary_max:
            parts.append(
                f"Salary: {job.salary_min or '?'} - {job.salary_max or '?'} "
                f"{job.salary_currency or ''}".strip()
            )
        parts += ["", job.description[:MAX_DESCRIPTION_CHARS]]

        return "\n".join(parts)

    def _to_analysis(self, reply: dict[str, Any], job: Job) -> JobAnalysis:
        """Convert a model reply into a validated :class:`JobAnalysis`."""
        raw_score = reply.get("score")
        if not isinstance(raw_score, (int, float)):
            raise AIError("Model reply had no numeric score", job_id=job.id)

        # Clamp rather than reject: a model that says 105 still meant
        # "excellent", and losing the whole analysis over it helps nobody.
        score = max(0.0, min(100.0, float(raw_score)))

        try:
            recommendation = Recommendation(str(reply.get("recommendation", "")).lower())
        except ValueError:
            recommendation = _recommendation_for(score)

        return JobAnalysis(
            job_id=job.id,
            score=score,
            recommendation=recommendation,
            summary=str(reply.get("summary", "")).strip(),
            strengths=_string_list(reply.get("strengths")),
            weaknesses=_string_list(reply.get("weaknesses")),
            missing_skills=_string_list(reply.get("missing_skills")),
            matched_keywords=_string_list(reply.get("matched_keywords")),
            model_name=self._model,
            source_content_hash=job.content_hash or job.compute_content_hash(),
        )


def _recommendation_for(score: float) -> Recommendation:
    """Derive a recommendation from a score, for replies that omit one."""
    if score >= 85:
        return Recommendation.STRONG_APPLY
    if score >= 70:
        return Recommendation.APPLY
    if score >= 50:
        return Recommendation.STRETCH
    return Recommendation.SKIP


def _string_list(value: Any) -> list[str]:
    """Coerce a model-supplied value into a clean list of strings."""
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


__all__ = ["ANALYSIS_SCHEMA", "SYSTEM_PROMPT", "JobAnalyzer"]
