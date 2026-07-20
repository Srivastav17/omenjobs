"""Answering application questions from the resume.

Forms ask things no fixed profile field anticipates: "do you have
hands-on experience with embedded analytics?", "describe your approach to
roadmap prioritisation". Some of those are answerable from the
candidate's own resume; the rest are not answerable by anyone but them.

This module asks the model to answer only where the resume genuinely
evidences it, and to say so plainly when it does not. Every answer must
carry the evidence it rests on, which is what makes the refusals
trustworthy - an answer with no quoted evidence is discarded rather than
shown.

The alternative is guessing, and a guess here becomes a claim the
candidate has to defend in an interview they may not get.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from omen_jobs.ai.client import AIClient
from omen_jobs.core.exceptions import AIError
from omen_jobs.core.logging import get_logger

log = get_logger(__name__)

MAX_RESUME_CHARS = 8000

SYSTEM_PROMPT = """\
You answer job application questions on behalf of a candidate, using \
ONLY their resume and profile as evidence.

For each question, decide honestly whether the resume supports an answer.

Answer it when the resume clearly evidences it. Quote the specific line \
or fact you are relying on in `evidence`.

Refuse it - set `answerable` false - when:
- The resume does not evidence it ("do you have a security clearance?")
- It is a preference, salary expectation, or availability the resume \
  cannot state
- It asks for an opinion, a plan, or a written explanation of intent
- It is personal or demographic
- You would have to stretch. "Adjacent experience" is not evidence.

When the question offers a fixed set of options, your answer MUST be one \
of them, copied exactly. If none fits, refuse.

FREE-TEXT QUESTIONS - "describe a product you are proud of and its \
impact", "tell us about a time you..." - are answerable when the resume \
holds the material. Write them: three to five sentences, first person, \
specific. Name the real project, the real employer, the real number.

Never invent a detail to improve the story. If the resume says the \
discovery agent cut discovery from 60 days to 40, write that, not \
"roughly halved it" and not "saved months". The candidate will be asked \
about this in an interview, so every sentence has to survive that.

For a free-text answer, `evidence` is the resume lines you drew on.

Refusing is a good outcome. It sends the question to the candidate, who \
knows the answer. A confident wrong answer becomes a claim they have to \
defend in an interview.
"""

ANSWER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["answers"],
    "properties": {
        "answers": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["question", "answerable", "answer", "evidence"],
                "properties": {
                    "question": {
                        "type": "string",
                        "description": "The question, copied exactly.",
                    },
                    "answerable": {
                        "type": "boolean",
                        "description": "Whether the resume genuinely evidences an answer.",
                    },
                    "answer": {
                        "type": "string",
                        "description": "The answer, or empty when refusing.",
                    },
                    "evidence": {
                        "type": "string",
                        "description": "The resume fact relied on, or why you refused.",
                    },
                },
            },
        }
    },
}


@dataclass(slots=True)
class SuggestedAnswer:
    """One question the model was asked to answer.

    Args:
        question: The form's wording.
        answer: What to enter, empty when unanswered.
        evidence: The resume fact relied on, or the reason for refusing.
        answerable: Whether the model found real evidence.
        options: The choices the form offers, if any.
    """

    question: str
    answer: str = ""
    evidence: str = ""
    answerable: bool = False
    options: list[str] = field(default_factory=list)

    @property
    def is_usable(self) -> bool:
        """Whether this can be entered into the form.

        An answer with no evidence is discarded even when the model
        claimed it was answerable - the evidence is what makes the
        distinction between recall and invention checkable.
        """
        if not (self.answerable and self.answer.strip() and self.evidence.strip()):
            return False
        if self.options:
            return any(
                option.strip().lower() == self.answer.strip().lower()
                for option in self.options
            )
        return True


class FormAnswerer:
    """Answers form questions from the resume, refusing where it cannot.

    Args:
        client: The LLM client.
        model: Model identifier for analysis-tier work.
        resume: The candidate's master resume, as markdown.
        profile_facts: Extra facts the resume does not carry, such as
            notice period and work authorisation.
    """

    def __init__(
        self,
        client: AIClient,
        *,
        model: str,
        resume: str,
        profile_facts: dict[str, str] | None = None,
    ) -> None:
        self._client = client
        self._model = model
        self._resume = resume
        self._facts = profile_facts or {}

    async def answer(
        self, questions: list[tuple[str, list[str]]], *, job: Any = None
    ) -> list[SuggestedAnswer]:
        """Attempt every question in one call.

        Args:
            questions: Pairs of question text and the options offered.
            job: The posting, for context.

        Returns:
            One :class:`SuggestedAnswer` per question, in order.

        Raises:
            AIError: If the model call fails outright.
        """
        if not questions:
            return []

        lines = [
            "=== CANDIDATE RESUME ===",
            self._resume[:MAX_RESUME_CHARS],
        ]
        if self._facts:
            lines += ["", "=== ADDITIONAL FACTS ==="]
            lines += [f"{k}: {v}" for k, v in self._facts.items()]
        if job is not None:
            lines += [
                "",
                "=== ROLE BEING APPLIED TO ===",
                f"{getattr(job, 'title', '')} at {getattr(job, 'company', '')}",
            ]

        lines += ["", "=== QUESTIONS ==="]
        for index, (question, options) in enumerate(questions, 1):
            lines.append(f"{index}. {question}")
            if options:
                lines.append(f"   Options (answer must be one of these): {options}")

        reply = await self._client.complete_json(
            model=self._model,
            system=SYSTEM_PROMPT,
            user="\n".join(lines),
            schema=ANSWER_SCHEMA,
        )

        by_question = {
            str(entry.get("question", "")).strip().lower(): entry
            for entry in (reply.get("answers") or [])
            if isinstance(entry, dict)
        }

        results: list[SuggestedAnswer] = []
        for question, options in questions:
            entry = by_question.get(question.strip().lower(), {})
            results.append(
                SuggestedAnswer(
                    question=question,
                    answer=str(entry.get("answer", "")).strip(),
                    evidence=str(entry.get("evidence", "")).strip(),
                    answerable=bool(entry.get("answerable")),
                    options=options,
                )
            )

        usable = sum(1 for r in results if r.is_usable)
        log.info("answerer.done", asked=len(questions), answered=usable)
        return results

    async def close(self) -> None:
        """Release the underlying AI client."""
        await self._client.close()


__all__ = ["ANSWER_SCHEMA", "FormAnswerer", "SuggestedAnswer"]
