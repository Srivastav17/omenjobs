"""Pre-application resume review.

The last check before a resume is sent. Tailoring drops material by
design, and dropping is exactly where it goes wrong: a skill the posting
explicitly asks for gets cut, a whole role disappears, the phone number
is missing, or the skills list shrinks to a handful of generic phrases
that clear no keyword filter.

Two passes, in this order:

- **Structural**, deterministic and cheap. Contact details, education,
  certifications, every role, bullet coverage, skill counts, and skill
  traceability. These are facts, not judgements, so they are checked in
  code rather than asked of a model.
- **Editorial**, from the model, with the master resume and the job
  description both in context. This catches what a rule cannot: a
  summary that misses the point of the role, an emphasis that buries the
  relevant experience.

Findings carry a severity. ``BLOCKING`` means do not send this. The
review never rewrites anything - it reports, and the user decides.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from omen_jobs.core.logging import get_logger

log = get_logger(__name__)

# A skills list shorter than this clears very few ATS keyword filters.
# The number is a floor, not a target.
MIN_SKILLS = 12
# A role reduced below this reads as filler rather than experience.
MIN_BULLETS_PER_RECENT_ROLE = 2
# How many of the most recent roles are held to that bullet floor. Older
# roles are legitimately compressed to a line.
RECENT_ROLE_COUNT = 3


class Severity(StrEnum):
    """How much a finding matters."""

    BLOCKING = "blocking"    # do not send this resume
    WARNING = "warning"      # send only after a look
    SUGGESTION = "suggestion"  # worth considering


@dataclass(frozen=True, slots=True)
class ReviewFinding:
    """One problem found in a tailored resume.

    Args:
        severity: How much it matters.
        category: Short area label, e.g. ``skills`` or ``contact``.
        message: What is wrong, in plain terms.
        fix: What to do about it, where there is an obvious answer.
    """

    severity: Severity
    category: str
    message: str
    fix: str = ""


@dataclass(slots=True)
class ReviewReport:
    """Everything the review found.

    Args:
        findings: Problems, in the order they were detected.
        jd_skill_coverage: Fraction of posting-relevant master skills that
            survived into the tailored resume, 0-1.
    """

    findings: list[ReviewFinding] = field(default_factory=list)
    jd_skill_coverage: float = 1.0
    overall: str = ""

    @property
    def blocking(self) -> list[ReviewFinding]:
        """Findings that mean the resume should not be sent."""
        return [f for f in self.findings if f.severity is Severity.BLOCKING]

    @property
    def warnings(self) -> list[ReviewFinding]:
        """Findings worth a look before sending."""
        return [f for f in self.findings if f.severity is Severity.WARNING]

    @property
    def suggestions(self) -> list[ReviewFinding]:
        """Findings that are improvements rather than defects."""
        return [f for f in self.findings if f.severity is Severity.SUGGESTION]

    @property
    def is_ready(self) -> bool:
        """Whether the resume is safe to send unattended."""
        return not self.blocking

    def sorted_findings(self) -> list[ReviewFinding]:
        """Findings ordered by severity, worst first."""
        order = {Severity.BLOCKING: 0, Severity.WARNING: 1, Severity.SUGGESTION: 2}
        return sorted(self.findings, key=lambda f: order[f.severity])


# --- Skill parsing --------------------------------------------------------

# Section headings whose content is a skills list.
_SKILL_HEADING = re.compile(r"^##\s*(skills|core skills|technical skills)\s*$", re.I)


def _unwrap_paragraphs(text: str) -> list[str]:
    """Join hard-wrapped lines back into logical paragraphs.

    A master resume wrapped at 79 columns splits its skills list mid-item,
    turning "GCP (Google Cloud\\nPlatform)" into two fragments and
    breaking the parenthesis tracking that keeps grouped skills whole.

    Args:
        text: A block of possibly hard-wrapped text.

    Returns:
        One string per blank-line-separated paragraph.
    """
    paragraphs: list[str] = []
    current: list[str] = []
    for line in text.splitlines():
        if line.strip():
            current.append(line.strip())
        elif current:
            paragraphs.append(" ".join(current))
            current = []
    if current:
        paragraphs.append(" ".join(current))
    return paragraphs


def split_skills(text: str) -> list[str]:
    """Split a skills blob into individual skills.

    Splits on commas at the top level only. A skill like "Vibe Coding
    (Cursor, Replit, v0)" is one skill, not four, and splitting naively
    would turn the parenthetical examples into phantom entries that then
    look like they are missing from every tailored resume.

    Args:
        text: A comma-separated skills string, possibly hard-wrapped and
            possibly with a leading ``Label:`` prefix per group.

    Returns:
        Cleaned individual skills.
    """
    skills: list[str] = []
    for line in _unwrap_paragraphs(text):
        # Strip a leading group label such as "AI-First Prototyping:".
        line = re.sub(r"^\*{0,2}[^:,()]{3,40}\*{0,2}:\s*", "", line)

        depth = 0
        current: list[str] = []
        for char in line:
            if char in "([":
                depth += 1
            elif char in ")]":
                depth = max(0, depth - 1)
            if char == "," and depth == 0:
                skills.append("".join(current))
                current = []
            else:
                current.append(char)
        skills.append("".join(current))

    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in skills:
        skill = raw.strip().strip(".").replace("**", "").strip()
        key = _normalise(skill)
        if len(skill) >= 2 and key and key not in seen:
            seen.add(key)
            cleaned.append(skill)
    return cleaned


def master_skills(master_resume: str) -> list[str]:
    """Extract every skill listed in the master resume.

    Args:
        master_resume: The master resume, as markdown.

    Returns:
        Individual skills from the skills section, in order.
    """
    collecting = False
    block: list[str] = []
    for line in master_resume.splitlines():
        if line.startswith("## "):
            collecting = bool(_SKILL_HEADING.match(line.strip()))
            continue
        if collecting:
            block.append(line)
    return split_skills("\n".join(block))


def _normalise(value: str) -> str:
    """Reduce a skill to a comparable key."""
    return re.sub(r"[^a-z0-9+#]+", " ", value.lower()).strip()


def _tokens(value: str) -> set[str]:
    """Meaningful words in a phrase, for loose matching."""
    stop = {"and", "the", "of", "for", "with", "in", "to", "a", "an"}
    return {w for w in _normalise(value).split() if len(w) > 2 and w not in stop}


def mentions(haystack: str, skill: str) -> bool:
    """Whether a body of text refers to a skill.

    Exact substring first, then a token-overlap fallback so "Go-to-Market
    Strategy" in a posting matches "GTM Strategy" in the resume. The
    fallback needs most words to overlap, which keeps "Data Strategy"
    from matching "Data Warehousing".

    Args:
        haystack: Text to search.
        skill: The skill to look for.

    Returns:
        ``True`` if the text plausibly refers to that skill.
    """
    hay = _normalise(haystack)
    needle = _normalise(skill)
    if not needle:
        return False
    if needle in hay:
        return True

    skill_tokens = _tokens(skill)
    if not skill_tokens:
        return False
    hay_tokens = set(hay.split())
    overlap = len(skill_tokens & hay_tokens) / len(skill_tokens)
    return overlap >= 0.75


# --- Structural review ----------------------------------------------------


def review_structure(
    *,
    master_resume: str,
    tailored: Any,
    rendered_markdown: str,
    profile: Any,
    job: Any,
) -> ReviewReport:
    """Run every deterministic check.

    Args:
        master_resume: The master resume, as markdown.
        tailored: The :class:`TailoredResume`.
        rendered_markdown: The final document, as it will be sent.
        profile: The user profile, for contact details.
        job: The target posting.

    Returns:
        A :class:`ReviewReport`.
    """
    report = ReviewReport()
    findings = report.findings

    findings.extend(_check_contact(rendered_markdown, profile))
    findings.extend(_check_sections(rendered_markdown))
    findings.extend(_check_roles(master_resume, tailored))
    findings.extend(_check_bullets(tailored))

    coverage_findings, coverage = _check_skills(master_resume, tailored, job)
    findings.extend(coverage_findings)
    report.jd_skill_coverage = coverage

    log.info(
        "review.structure",
        findings=len(findings),
        blocking=len(report.blocking),
        coverage=round(coverage, 2),
    )
    return report


def _check_contact(rendered: str, profile: Any) -> list[ReviewFinding]:
    """Verify the reachable details actually made it onto the page.

    A resume that cannot be replied to fails at the first hurdle, and it
    is the easiest thing in the world to lose in a template change.
    """
    out: list[ReviewFinding] = []
    personal = getattr(profile, "personal", None)
    if personal is None:
        return out

    required = [
        ("name", getattr(personal, "full_name", ""), Severity.BLOCKING),
        ("email", getattr(personal, "email", ""), Severity.BLOCKING),
        ("phone", getattr(personal, "phone", ""), Severity.BLOCKING),
    ]
    for label, value, severity in required:
        if not value:
            out.append(
                ReviewFinding(
                    severity,
                    "contact",
                    f"No {label} in your profile, so none is on the resume.",
                    f"Set personal.{label} in config/profile.yaml.",
                )
            )
        elif not _contains_loosely(rendered, value):
            out.append(
                ReviewFinding(
                    severity,
                    "contact",
                    f"Your {label} is missing from the rendered resume.",
                    "This is a rendering fault - report it rather than sending.",
                )
            )

    city = getattr(getattr(personal, "address", None), "city", "")
    if city and city.lower() not in rendered.lower():
        out.append(
            ReviewFinding(
                Severity.WARNING,
                "contact",
                "Your location is not on the resume.",
                "Recruiters filter on location; add it to the contact line.",
            )
        )

    linkedin = getattr(getattr(profile, "links", None), "linkedin", "")
    if linkedin and "linkedin" not in rendered.lower():
        out.append(
            ReviewFinding(
                Severity.SUGGESTION,
                "contact",
                "Your LinkedIn profile is not linked.",
                "It is the first thing most recruiters open.",
            )
        )
    return out


def _contains_loosely(haystack: str, needle: str) -> bool:
    """Substring match ignoring spacing and punctuation.

    A phone number rendered "+91 98765 43210" must match a profile value
    written "+919876543210".
    """
    strip = re.compile(r"[^a-z0-9@.]+")
    return strip.sub("", needle.lower()) in strip.sub("", haystack.lower())


def _check_sections(rendered: str) -> list[ReviewFinding]:
    """Verify no whole section vanished between master and output."""
    out: list[ReviewFinding] = []
    expectations = (
        ("summary", Severity.WARNING, "A resume with no summary buries your pitch."),
        ("experience", Severity.BLOCKING, "There is no experience section."),
        ("education", Severity.WARNING, "Your degrees are missing."),
        ("skills", Severity.BLOCKING, "There is no skills section to keyword-match."),
    )
    lowered = rendered.lower()
    for name, severity, message in expectations:
        if f"## {name}" not in lowered:
            out.append(
                ReviewFinding(
                    severity, "sections", message, f"Expected a '{name}' section."
                )
            )
    return out


def _check_roles(master_resume: str, tailored: Any) -> list[ReviewFinding]:
    """Verify every employer in the master survived into the output.

    A silently dropped role leaves an unexplained gap in the timeline,
    which is worse than a role the reader skims past.
    """
    out: list[ReviewFinding] = []
    master_employers = _master_employers(master_resume)
    kept = {_normalise(getattr(r, "company", "")) for r in getattr(tailored, "roles", [])}

    for employer in master_employers:
        if _normalise(employer) not in kept:
            out.append(
                ReviewFinding(
                    Severity.WARNING,
                    "experience",
                    f"{employer} was dropped, leaving a gap in your timeline.",
                    "Keep every role; shorten the bullets instead.",
                )
            )
    return out


def _master_employers(master_resume: str) -> list[str]:
    """Return employer names from the master resume's experience section."""
    employers: list[str] = []
    in_experience = False
    for line in master_resume.splitlines():
        if line.startswith("## "):
            in_experience = line[3:].strip().lower().startswith("experience")
            continue
        if not in_experience:
            continue
        match = re.match(r"\*\*(?P<employer>.+?)\*\*", line.strip())
        if match:
            employers.append(match.group("employer").strip())
    return employers


def _check_bullets(tailored: Any) -> list[ReviewFinding]:
    """Verify recent roles kept enough substance to be worth reading."""
    out: list[ReviewFinding] = []
    roles = list(getattr(tailored, "roles", []))

    for role in roles:
        if not getattr(role, "bullets", []):
            out.append(
                ReviewFinding(
                    Severity.BLOCKING,
                    "experience",
                    f"{role.company} has no bullet points at all.",
                    "An empty role reads as padding; give it at least one.",
                )
            )

    for role in roles[:RECENT_ROLE_COUNT]:
        count = len(getattr(role, "bullets", []))
        if 0 < count < MIN_BULLETS_PER_RECENT_ROLE:
            out.append(
                ReviewFinding(
                    Severity.WARNING,
                    "experience",
                    f"{role.company} is your recent work but kept only "
                    f"{count} bullet.",
                    "Recent roles carry the most weight; keep 3-5.",
                )
            )
    return out


def _check_skills(
    master_resume: str, tailored: Any, job: Any
) -> tuple[list[ReviewFinding], float]:
    """Check skill count, traceability, and coverage of the posting.

    Three distinct failures live here:

    - Too few skills to clear a keyword filter.
    - Skills in the output that are not in the master, which is quiet
      fabrication the numeric guard cannot see.
    - Skills the posting asks for that the master has and the tailoring
      dropped, which is the most costly of the three.
    """
    out: list[ReviewFinding] = []
    listed = [str(s) for s in getattr(tailored, "skills", [])]
    available = master_skills(master_resume)
    description = getattr(job, "description", "") or ""

    if len(listed) < MIN_SKILLS:
        out.append(
            ReviewFinding(
                Severity.WARNING,
                "skills",
                f"Only {len(listed)} skills listed; you have {len(available)} "
                "in your master resume.",
                f"Keyword filters reward breadth - aim for {MIN_SKILLS}+.",
            )
        )

    # Backstop. The tailor already filters untraceable skills out, so
    # anything reaching here means that filter failed and the resume is
    # claiming something the candidate cannot evidence.
    untraceable = [s for s in listed if not any(_normalise(s) == _normalise(m) for m in available)]
    if untraceable:
        out.append(
            ReviewFinding(
                Severity.BLOCKING,
                "skills",
                "Skills claimed that are not in your master resume: "
                + ", ".join(untraceable[:6]),
                "Remove them, or add them to config/resume.md if genuine.",
            )
        )

    # Not a defect: the model lifting requirement phrases out of the
    # posting is expected, and they were removed. Reported so the removal
    # is visible, and so a genuinely missing skill can be added upstream.
    removed = [str(s) for s in getattr(tailored, "dropped_skills", [])]
    if removed:
        out.append(
            ReviewFinding(
                Severity.SUGGESTION,
                "skills",
                "Removed skills the posting asked for but your master resume "
                "does not evidence: " + ", ".join(removed[:6]),
                "If any are genuinely yours, add them to config/resume.md.",
            )
        )

    # The skills that matter most: ones the posting asks for AND the
    # candidate genuinely has. Dropping one of these is the expensive
    # mistake, because it is a match the filter will never see.
    relevant = [s for s in available if mentions(description, s)]
    missing = [s for s in relevant if not any(_normalise(s) == _normalise(l) for l in listed)]

    coverage = 1.0 if not relevant else (len(relevant) - len(missing)) / len(relevant)

    if missing:
        severity = Severity.BLOCKING if coverage < 0.5 else Severity.WARNING
        out.append(
            ReviewFinding(
                severity,
                "skills",
                "This posting asks for skills you have but the resume omits: "
                + ", ".join(missing[:8]),
                "Add them back - they are in your master resume already.",
            )
        )

    return out, coverage


__all__ = [
    "MIN_SKILLS",
    "ReviewFinding",
    "ReviewReport",
    "Severity",
    "master_skills",
    "mentions",
    "review_structure",
    "split_skills",
]
