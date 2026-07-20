"""User profile loading.

The profile is the single source of truth for every reusable answer: form
fields, cover letter facts, and screening questions. It is deliberately
separate from ``Settings`` because it is personal data with a different
lifecycle - it changes rarely, and it must never be committed.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from omen_jobs.core.exceptions import ConfigurationError
from omen_jobs.core.paths import resolve_paths


class Address(BaseModel):
    """Postal address, used by forms that require one."""

    model_config = ConfigDict(str_strip_whitespace=True)

    line1: str = ""
    city: str = ""
    state: str = ""
    postal_code: str = ""
    country: str = ""

    def one_line(self) -> str:
        """Render the address as a single comma-separated string."""
        parts = [self.line1, self.city, self.state, self.postal_code, self.country]
        return ", ".join(part for part in parts if part)


class Personal(BaseModel):
    """Identity fields required by essentially every application form."""

    model_config = ConfigDict(str_strip_whitespace=True)

    full_name: str = Field(min_length=1)
    email: str = Field(min_length=3)
    phone: str = ""
    address: Address = Field(default_factory=Address)

    @property
    def first_name(self) -> str:
        """Best-effort first name, for forms that split the name field."""
        return self.full_name.split()[0] if self.full_name.split() else ""

    @property
    def last_name(self) -> str:
        """Best-effort last name, for forms that split the name field."""
        parts = self.full_name.split()
        return parts[-1] if len(parts) > 1 else ""


class Links(BaseModel):
    """Profile URLs commonly requested by application forms."""

    model_config = ConfigDict(str_strip_whitespace=True)

    linkedin: str = ""
    github: str = ""
    portfolio: str = ""


class Education(BaseModel):
    """A single education entry."""

    model_config = ConfigDict(str_strip_whitespace=True)

    institution: str = ""
    degree: str = ""
    field_of_study: str = ""
    start_year: int | None = None
    end_year: int | None = None
    grade: str = ""


class Experience(BaseModel):
    """A single employment entry.

    ``highlights`` is the factual ground truth the resume optimizer is
    allowed to draw from. It may reword these; it may not invent new ones.
    """

    model_config = ConfigDict(str_strip_whitespace=True)

    company: str = ""
    title: str = ""
    location: str = ""
    start_date: str = ""       # "YYYY-MM"
    end_date: str | None = None
    is_current: bool = False
    highlights: list[str] = Field(default_factory=list)


class Preferences(BaseModel):
    """Reusable answers to standard screening questions."""

    model_config = ConfigDict(str_strip_whitespace=True)

    notice_period_days: int = Field(default=0, ge=0, le=365)
    current_salary: float | None = None
    expected_salary: float | None = None
    currency: str = "INR"
    preferred_locations: list[str] = Field(default_factory=list)
    willing_to_relocate: bool = True
    work_authorization: str = ""
    requires_visa_sponsorship: bool = False
    years_of_experience: float = Field(default=0, ge=0, le=60)
    earliest_start_date: date | None = None


class Screening(BaseModel):
    """Standard yes/no screening answers forms ask on every application.

    Recorded once so they stop being retyped. Every value is a plain
    string because forms word their options differently ("Yes", "yes",
    "I am authorized"); the filler matches against whatever options the
    form actually offers.

    A blank is left blank rather than assumed - "have you been convicted
    of a crime" defaulting to anything is not a default this tool gets to
    pick.
    """

    model_config = ConfigDict(str_strip_whitespace=True)

    legally_authorized: str = ""      # authorised to work in the country
    work_status: str = ""             # citizen / work visa / needs sponsorship
    # Separate from work_status on purpose. "Indian citizen" recorded as a
    # work authorisation does not answer "Nationality", and reading one
    # out of the other is the kind of inference that puts a wrong answer
    # on a real application.
    nationality: str = ""             # e.g. "India|Indian"
    citizenship: str = ""             # e.g. "India|Indian"
    requires_sponsorship: str = ""    # now or in future
    related_to_employee: str = ""     # family/personal relationship at the company
    previously_employed: str = ""     # worked there before
    non_compete: str = ""             # bound by a non-compete
    acknowledgement: str = ""         # generic consent/acknowledge checkbox
    open_to_hybrid: str = ""          # willing to work hybrid from their office
    open_to_onsite: str = ""          # willing to work fully onsite
    criminal_record: str = ""         # asked by some employers; blank by default
    how_did_you_hear: str = ""
    current_company: str = ""
    current_title: str = ""


class SelfIdentification(BaseModel):
    """Voluntary demographic answers for EEO sections.

    Every field is blank by default and stays blank unless the user fills
    it in. These questions are voluntary by law in most jurisdictions, and
    none of them can be inferred - guessing someone's gender from their
    name, or their disability status from anything at all, is not a thing
    this tool will do. Recording them here is opt-in and simply saves
    re-typing the same answers on every application.

    Values must match the wording the form offers, e.g. "Male", "Female",
    "Decline to self-identify", "Yes", "No".
    """

    model_config = ConfigDict(str_strip_whitespace=True)

    gender: str = ""
    pronouns: str = ""          # e.g. "He/Him" - stated, never inferred
    lgbtq: str = ""
    disability: str = ""
    veteran_status: str = ""
    ethnicity: str = ""
    selfid_consent: str = ""    # consent to process the answers above


class UserProfile(BaseModel):
    """The complete reusable profile fed to forms and AI prompts."""

    model_config = ConfigDict(validate_assignment=True)

    personal: Personal
    links: Links = Field(default_factory=Links)
    self_identification: SelfIdentification = Field(
        default_factory=SelfIdentification
    )
    screening: Screening = Field(default_factory=Screening)
    education: list[Education] = Field(default_factory=list)
    experience: list[Experience] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    preferences: Preferences = Field(default_factory=Preferences)

    @field_validator("skills")
    @classmethod
    def _clean_skills(cls, value: list[str]) -> list[str]:
        """Drop blanks and de-duplicate while preserving order."""
        seen: set[str] = set()
        cleaned: list[str] = []
        for skill in value:
            item = skill.strip()
            key = item.lower()
            if item and key not in seen:
                seen.add(key)
                cleaned.append(item)
        return cleaned

    def known_facts(self) -> dict[str, Any]:
        """Return a flat dict of verifiable facts for prompt grounding.

        The resume optimizer is constrained to this set, which is how the
        no-fabrication rule is enforced rather than merely requested.

        Returns:
            A mapping of fact names to values.
        """
        return {
            "full_name": self.personal.full_name,
            "years_of_experience": self.preferences.years_of_experience,
            "skills": list(self.skills),
            "companies": [e.company for e in self.experience if e.company],
            "titles": [e.title for e in self.experience if e.title],
            "highlights": [h for e in self.experience for h in e.highlights if h],
            "degrees": [e.degree for e in self.education if e.degree],
            "institutions": [e.institution for e in self.education if e.institution],
        }


def load_profile(
    path: Path | None = None, *, root: Path | None = None
) -> UserProfile:
    """Load and validate the user profile from YAML.

    Args:
        path: Explicit profile path. Defaults to ``<root>/config/profile.yaml``.
        root: Project root, used to derive the default path.

    Returns:
        A validated :class:`UserProfile`.

    Raises:
        ConfigurationError: If the file is missing, unparseable, or invalid.
    """
    paths = resolve_paths(root)
    profile_path = path or (paths.config_dir / "profile.yaml")

    if not profile_path.is_file():
        raise ConfigurationError(
            "User profile not found. Copy config/profile.example.yaml to "
            "config/profile.yaml and fill it in.",
            path=str(profile_path),
        )

    try:
        raw = yaml.safe_load(profile_path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ConfigurationError(
            "User profile is not valid YAML", path=str(profile_path), detail=str(exc)
        ) from exc

    if not isinstance(raw, dict):
        raise ConfigurationError(
            "User profile must be a YAML mapping", path=str(profile_path)
        )

    try:
        return UserProfile.model_validate(raw)
    except Exception as exc:
        raise ConfigurationError(
            "User profile failed validation", path=str(profile_path), detail=str(exc)
        ) from exc


__all__ = [
    "Address",
    "Education",
    "Experience",
    "Links",
    "Personal",
    "Preferences",
    "UserProfile",
    "load_profile",
]
