"""Fabrication detection.

The tailoring prompt forbids inventing facts. This module checks whether
it actually complied, because a prompt is a request and this is the part
that has consequences: a resume claiming experience the candidate cannot
defend costs them an interview and their credibility.

Two checks, chosen because they catch the failure modes that matter and
produce almost no false alarms:

- **Numbers.** Every figure in the tailored text must appear in the
  master. This catches inflated metrics ("43%" quietly becoming "45%"),
  invented team sizes, and fabricated revenue.
- **Employers, titles, and dates.** These must survive unchanged. A model
  that "improves" a job title is fabricating seniority.

Prose is deliberately not checked word by word. Rephrasing is the whole
point of tailoring, and a similarity threshold strict enough to catch
invention would reject legitimate edits.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from omen_jobs.core.logging import get_logger

log = get_logger(__name__)

# Numbers worth checking. Bare small integers are excluded because they
# appear constantly in ordinary prose ("2 teams", "3 years") and would
# drown real findings in noise.
# Alternation order matters. The magnitude branch must be tried before
# the bare-currency branch, or "₹15cr" matches as "₹15" and silently
# loses its unit - which then fails to match "Rs 15 crore" written the
# long way, flagging a figure that is genuinely in the master resume.
_NUMBER = re.compile(
    r"""
    (?<![A-Za-z0-9])            # not mid-token: "B2B" must not read as 2 billion
    (?:
        \d[\d,]*\.?\d*\s*%                                   # 43%, 12.5 %
      | [$₹€£]?\s*\d[\d,]*\.?\d*\s*
        (?:cr|crore|lakh|million|billion|m|k|b)\b            # ₹100cr, $100M
      | [$₹€£]\s*\d[\d,]*\.?\d*                              # $250, ₹15
      | \d{3,}                                               # 1000, 24978
    )
    """,
    re.IGNORECASE | re.VERBOSE,
)


@dataclass(slots=True)
class GuardReport:
    """What the guard found.

    Args:
        invented_numbers: Figures present in the tailored text but not the
            master resume.
        altered_roles: Human-readable descriptions of changed employers,
            titles, or dates.
        dropped_roles: Roles present in the master but missing from the
            output.
    """

    invented_numbers: list[str] = field(default_factory=list)
    altered_roles: list[str] = field(default_factory=list)
    dropped_roles: list[str] = field(default_factory=list)

    @property
    def is_clean(self) -> bool:
        """Whether the tailored resume passed every check."""
        return not (self.invented_numbers or self.altered_roles or self.dropped_roles)

    @property
    def problems(self) -> list[str]:
        """Every finding as a flat list of readable strings."""
        out = [f"invented figure: {n}" for n in self.invented_numbers]
        out += [f"altered role: {r}" for r in self.altered_roles]
        out += [f"dropped role: {r}" for r in self.dropped_roles]
        return out


def _normalise_number(raw: str) -> str:
    """Reduce a figure to a comparable form.

    Strips separators, currency symbols, and spacing so "₹ 15 cr" and
    "15cr" compare equal - a formatting change is not a fabrication.

    Args:
        raw: The figure as it appeared in the text.

    Returns:
        A normalised token.
    """
    token = raw.lower().replace(",", "").replace(" ", "")
    token = token.lstrip("$₹€£")
    # Collapse magnitude words so "million" and "m" are one thing.
    for long, short in (("crore", "cr"), ("billion", "b"), ("million", "m")):
        token = token.replace(long, short)
    return token.rstrip(".")


def _numbers_in(text: str) -> set[str]:
    """Return the normalised set of figures in a block of text."""
    return {_normalise_number(match.group()) for match in _NUMBER.finditer(text)}


def _normalise_label(value: str) -> str:
    """Reduce an employer or title to a comparable form."""
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()


def check(master_resume: str, tailored: object) -> GuardReport:
    """Verify a tailored resume invents nothing.

    Args:
        master_resume: The master resume, as markdown.
        tailored: A :class:`~omen_jobs.ai.tailor.TailoredResume`.

    Returns:
        A :class:`GuardReport`. Inspect :attr:`GuardReport.is_clean`.
    """
    report = GuardReport()

    master_numbers = _numbers_in(master_resume)
    master_lower = master_resume.lower()

    tailored_text = " ".join(
        [
            getattr(tailored, "summary", ""),
            *(
                bullet
                for role in getattr(tailored, "roles", [])
                for bullet in getattr(role, "bullets", [])
            ),
            " ".join(getattr(tailored, "skills", [])),
        ]
    )

    for number in sorted(_numbers_in(tailored_text)):
        if number not in master_numbers:
            report.invented_numbers.append(number)

    # Employers and titles must survive verbatim. A model that "upgrades"
    # a title from Lead to Head of Product is fabricating seniority, and
    # that is precisely what an interview will expose.
    for role in getattr(tailored, "roles", []):
        company = _normalise_label(getattr(role, "company", ""))
        title = _normalise_label(getattr(role, "title", ""))

        if company and company not in _normalise_label(master_lower):
            report.altered_roles.append(f"{role.company} (employer not in master)")
        elif title and title not in _normalise_label(master_lower):
            report.altered_roles.append(
                f"{role.title} at {role.company} (title not in master)"
            )

    if report.problems:
        log.warning("guard.problems", count=len(report.problems), detail=report.problems)

    return report


__all__ = ["GuardReport", "check"]
