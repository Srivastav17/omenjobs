"""Outstanding application questions.

Every run leaves some questions unanswered: the rules did not recognise
them and the resume did not evidence them. Those used to vanish into a
log line, so the same question came back on the next application and the
one after that.

They are recorded here instead, so they can be answered once - in
conversation, at a terminal, wherever - and written back to the profile.
The point is that answering a question is permanent rather than per-form.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from omen_jobs.core.clock import utcnow
from omen_jobs.core.logging import get_logger

log = get_logger(__name__)


@dataclass(slots=True)
class OpenQuestion:
    """A question no rule and no resume fact could answer.

    Args:
        question: The form's wording.
        options: The choices offered, if it is a fixed list.
        company: Who asked it.
        job_title: The role it was asked for.
        required: Whether the form marks it mandatory.
        why_unanswered: The reason, when the model gave one.
        first_seen: When it was first recorded.
        times_seen: How often it has come up.
    """

    question: str
    options: list[str] = field(default_factory=list)
    company: str = ""
    job_title: str = ""
    required: bool = False
    why_unanswered: str = ""
    first_seen: str = ""
    times_seen: int = 1

    @property
    def key(self) -> str:
        """A stable identity, so the same question is not stored twice."""
        return " ".join(self.question.lower().split())[:160]


class QuestionLog:
    """Stores open questions between runs.

    Args:
        path: The JSON file to persist to, under ``data/``.
    """

    def __init__(self, path: Path) -> None:
        self._path = path

    def load(self) -> list[OpenQuestion]:
        """Return every recorded question, most-asked first."""
        if not self._path.is_file():
            return []
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("questions.unreadable", error=str(exc))
            return []
        items = [OpenQuestion(**entry) for entry in raw if isinstance(entry, dict)]
        return sorted(items, key=lambda q: (-q.times_seen, q.question))

    def record(self, questions: list[OpenQuestion]) -> int:
        """Merge newly-seen questions into the log.

        A question already recorded has its counter incremented rather
        than being duplicated, which is what makes "this keeps coming up"
        visible.

        Args:
            questions: Questions from this run.

        Returns:
            How many were new.
        """
        existing = {q.key: q for q in self.load()}
        new_count = 0

        for question in questions:
            found = existing.get(question.key)
            if found is None:
                question.first_seen = question.first_seen or utcnow().isoformat()
                existing[question.key] = question
                new_count += 1
            else:
                found.times_seen += 1
                # Keep the most recent context: the newest asker is the
                # one the user is most likely to be looking at.
                found.company = question.company or found.company
                found.job_title = question.job_title or found.job_title
                found.why_unanswered = question.why_unanswered or found.why_unanswered

        self._write(list(existing.values()))
        log.info("questions.recorded", new=new_count, total=len(existing))
        return new_count

    def resolve(self, question_key: str) -> bool:
        """Remove a question once it has been answered.

        Args:
            question_key: The question's :attr:`OpenQuestion.key`.

        Returns:
            ``True`` if one was removed.
        """
        remaining = [q for q in self.load() if q.key != question_key]
        if len(remaining) == len(self.load()):
            return False
        self._write(remaining)
        return True

    def clear(self) -> None:
        """Forget every recorded question."""
        self._write([])

    def _write(self, questions: list[OpenQuestion]) -> None:
        """Persist the log, tolerating a missing directory."""
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(
                json.dumps([asdict(q) for q in questions], indent=2),
                encoding="utf-8",
            )
        except OSError as exc:
            log.warning("questions.unwritable", error=str(exc))


def from_fill(plan: Any, suggestions: list[Any], job: Any) -> list[OpenQuestion]:
    """Build the open-question list from a completed fill.

    Args:
        plan: The :class:`FillPlan` after filling.
        suggestions: What the answerer returned.
        job: The posting.

    Returns:
        Questions that remain genuinely unanswered.
    """
    reasons = {
        s.question: s.evidence for s in suggestions if not getattr(s, "is_usable", False)
    }

    questions: list[OpenQuestion] = []
    for form_field in getattr(plan, "unmapped", []):
        label = (form_field.label or "").strip()
        # Unlabelled controls and file inputs are not questions anyone can
        # answer in conversation.
        if len(label) < 8 or form_field.kind.value == "file":
            continue
        questions.append(
            OpenQuestion(
                question=label,
                options=list(form_field.options),
                company=getattr(job, "company", ""),
                job_title=getattr(job, "title", ""),
                required=bool(form_field.required),
                why_unanswered=reasons.get(label, ""),
                first_seen=utcnow().isoformat(),
            )
        )
    return questions


def parse_timestamp(value: str) -> datetime | None:
    """Parse a stored ISO timestamp, tolerating a bad one."""
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


__all__ = ["OpenQuestion", "QuestionLog", "from_fill", "parse_timestamp"]
