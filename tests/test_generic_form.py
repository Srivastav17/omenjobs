"""Tests for the generic label-matching form adapter.

Covers the forms Greenhouse's id-based adapter cannot touch: hand-built
company career pages, which is most large employers.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from omen_jobs.sites.forms.base import FieldKind, FormField
from omen_jobs.sites.forms.generic import (
    GenericForm,
    _closest_option,
    match_key,
    profile_answers,
)


class FakeAddress:
    city = "Hyderabad"
    country = "India"


class FakePersonal:
    full_name = "Gaurav Srivastava"
    email = "g@example.com"
    phone = "+919876543210"
    address = FakeAddress()


class FakeLinks:
    linkedin = "https://linkedin.com/in/g"
    github = ""
    portfolio = ""


class FakePrefs:
    years_of_experience = 18.0
    notice_period_days = 30
    currency = "INR"
    expected_salary = None
    current_salary = None
    willing_to_relocate = True


class FakeScreening:
    legally_authorized = "Yes"
    requires_sponsorship = "No"
    related_to_employee = "No"
    previously_employed = "No"
    non_compete = ""
    acknowledgement = "Yes"
    how_did_you_hear = ""
    current_company = "iCIMS"
    current_title = "Senior Product Manager"


class FakeProfile:
    personal = FakePersonal()
    links = FakeLinks()
    preferences = FakePrefs()
    screening = FakeScreening()


def field(label: str, kind: FieldKind = FieldKind.TEXT, **kw: Any) -> FormField:
    return FormField(selector=f"#{abs(hash(label)) % 99999}", label=label, kind=kind, **kw)


def plan_for(fields: list[FormField], resume: Path | None = None) -> Any:
    return GenericForm().plan(fields, profile=FakeProfile(), resume_path=resume)


# --- Label matching -------------------------------------------------------


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("First Name", "first_name"),
        ("Last Name", "last_name"),
        ("Email", "email"),
        ("Phone", "phone"),
        ("Are you legally authorized to work in the United States?", "legally_authorized"),
        ("Will you now or in the future require sponsorship?", "requires_sponsorship"),
        ("Have you been employed by Okta, Inc. or any of its subsidiaries?", "previously_employed"),
        ("To the best of your knowledge, do you have a family member here?", "related_to_employee"),
        ("I acknowledge", "acknowledgement"),
        ("Current Company", "current_company"),
    ],
)
def test_labels_map_to_profile_keys(label: str, expected: str) -> None:
    """Hand-built forms are matched by their visible wording."""
    assert match_key(label) == expected


def test_specific_patterns_beat_general_ones() -> None:
    """"First Name" must not fall through to the bare name pattern."""
    assert match_key("First Name") == "first_name"
    assert match_key("Nature of Disability") == "disability_nature"


@pytest.mark.parametrize(
    "label",
    [
        "Do you have any outside business activities?",
        "Describe a product you admire",
        "If yes, please describe",
    ],
)
def test_questions_with_no_recorded_answer_are_not_guessed(label: str) -> None:
    """An open question is left for the user rather than invented."""
    assert not plan_for([field(label, required=True)]).entries


# --- Resume handling ------------------------------------------------------


def test_the_resume_only_goes_to_a_file_input(tmp_path: Path) -> None:
    r"""Forms offer an Upload-or-Paste pair.

    A path typed into the paste box puts a Windows path where the
    resume text belongs, reaching the employer as a broken
    submission.
    """
    resume = tmp_path / "cv.pdf"
    resume.write_bytes(b"%PDF")
    plan = plan_for(
        [field("Resume/CV", FieldKind.TEXTAREA), field("Resume", FieldKind.FILE)], resume
    )
    assert len(plan.entries) == 1
    assert plan.entries[0].field.kind is FieldKind.FILE


def test_the_resume_is_attached_only_once(tmp_path: Path) -> None:
    """Several file inputs must not each receive a copy."""
    resume = tmp_path / "cv.pdf"
    resume.write_bytes(b"%PDF")
    plan = plan_for(
        [field("Resume", FieldKind.FILE), field("CV", FieldKind.FILE)], resume
    )
    assert len(plan.entries) == 1


# --- Option matching ------------------------------------------------------


def test_a_recorded_answer_must_exist_among_the_options() -> None:
    """Forcing "Yes" into a dropdown that offers other wording fails
    silently or selects the wrong thing."""
    plan = plan_for(
        [field("Are you legally authorized to work?", FieldKind.SELECT,
               options=["Select...", "I am authorized", "I am not"])]
    )
    assert not plan.entries
    assert plan.unmapped


def test_a_prefix_match_is_accepted() -> None:
    """"Yes" finds "Yes, I am authorized"."""
    assert _closest_option(["No", "Yes, I am authorized"], "Yes") == "Yes, I am authorized"


def test_an_unrelated_option_is_refused() -> None:
    """Picking the nearest-looking option on an attestation is not a
    guess worth making."""
    assert _closest_option(["Maybe", "Unsure"], "Yes") is None


# --- Profile flattening ---------------------------------------------------


def test_screening_answers_are_available() -> None:
    """Recorded screening answers reach the matcher."""
    answers = profile_answers(FakeProfile())
    assert answers["legally_authorized"] == "Yes"
    assert answers["requires_sponsorship"] == "No"
    assert answers["current_company"] == "iCIMS"


def test_blank_screening_answers_are_omitted() -> None:
    """A blank stays blank rather than becoming an empty submission."""
    assert "non_compete" not in profile_answers(FakeProfile())


def test_an_empty_form_is_a_blocker() -> None:
    """A page with no fields is not a filled form."""
    plan = plan_for([])
    assert plan.blockers
    assert not plan.can_submit


def test_a_submit_button_is_never_filled() -> None:
    """The one element that must stay untouched.

    On Okta's form the submit button inherited a nearby "First Name"
    label and the filler tried to type into it. Playwright refused, but
    the attempt should never be planned.
    """
    plan = plan_for([field("First Name", FieldKind.UNKNOWN)])
    submit = FormField(
        selector="#edit-submit-button", label="Submit Application", kind=FieldKind.UNKNOWN
    )
    assert not any("submit" in e.field.selector for e in plan_for([submit]).entries)
    assert plan  # the ordinary field still plans normally


# --- Alternative answers --------------------------------------------------


def test_alternatives_let_one_answer_fit_many_forms() -> None:
    """Forms offer different sets for the same question.

    "How did you hear about us" is Company Website on one form, only
    LinkedIn and Other on the next. A pipe-separated preference list
    satisfies both instead of the field silently staying empty.
    """
    recorded = "Company Website|LinkedIn|Other"
    assert _closest_option(["LinkedIn", "Indeed"], recorded) == "LinkedIn"
    assert _closest_option(["Company Website", "Glassdoor"], recorded) == "Company Website"
    assert _closest_option(["Referral", "Other"], recorded) == "Other"


def test_alternatives_are_tried_in_order() -> None:
    """The first listed alternative wins when several are offered."""
    assert (
        _closest_option(["Other", "LinkedIn", "Company Website"], "Company Website|LinkedIn")
        == "Company Website"
    )


def test_no_alternative_matching_is_still_refused() -> None:
    """A list of alternatives is not licence to pick anything."""
    assert _closest_option(["Carrier pigeon"], "Company Website|LinkedIn") is None
