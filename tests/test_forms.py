"""Tests for application form filling.

The planner is what these cover: what gets a value, what is deliberately
left alone, and what stops the run. A field filled with a confident guess
reaches a real employer under the user's name, so "left alone" is a
correct outcome and is tested as one.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from omen_jobs.sites.forms.base import FieldKind, FillPlan, FormField
from omen_jobs.sites.forms.greenhouse import (
    GreenhouseForm,
    _canonical_option,
    _kind_for,
    _match_label,
    _profile_answers,
)


class FakeAddress:
    city = "Hyderabad"
    country = "India"


class FakePersonal:
    full_name = "Gaurav Srivastava"
    email = "you@example.com"
    phone = "+919876543210"
    address = FakeAddress()


class FakeLinks:
    linkedin = "https://www.linkedin.com/in/gaurav-productgrowth"
    github = ""
    portfolio = ""


class FakePreferences:
    years_of_experience = 18.0
    notice_period_days = 30


class FakeProfile:
    personal = FakePersonal()
    links = FakeLinks()
    preferences = FakePreferences()


def field(
    selector: str, label: str = "", kind: FieldKind = FieldKind.TEXT, required: bool = False
) -> FormField:
    """Build a form field."""
    return FormField(selector=selector, label=label, kind=kind, required=required)


@pytest.fixture
def resume(tmp_path: Path) -> Path:
    """A resume file that exists on disk."""
    path = tmp_path / "resume-v1.pdf"
    path.write_bytes(b"%PDF-1.4 test")
    return path


def plan_for(fields: list[FormField], **kwargs: Any) -> FillPlan:
    """Plan a fill with sensible defaults."""
    options: dict[str, Any] = {
        "profile": FakeProfile(),
        "resume_path": None,
        "captcha_present": False,
    }
    options.update(kwargs)
    return GreenhouseForm().plan(fields, **options)


# --- Field classification -------------------------------------------------


def test_a_combobox_is_not_treated_as_a_text_field() -> None:
    """react-select ignores a plain value assignment.

    Treating it as text sets the DOM value without the keystrokes the
    widget listens for, so the field submits empty while looking filled.
    """
    kind = _kind_for({"tag": "input", "type": "text", "role": "combobox"})
    assert kind is FieldKind.COMBOBOX


def test_ordinary_inputs_classify_normally() -> None:
    """Type attributes map to the expected kinds."""
    assert _kind_for({"tag": "input", "type": "file"}) is FieldKind.FILE
    assert _kind_for({"tag": "input", "type": "tel"}) is FieldKind.PHONE
    assert _kind_for({"tag": "select", "type": ""}) is FieldKind.SELECT
    assert _kind_for({"tag": "textarea", "type": "textarea"}) is FieldKind.TEXTAREA


# --- Option matching ------------------------------------------------------


def test_option_matching_ignores_dialling_codes() -> None:
    """"India +91" and "India" name the same country."""
    assert _canonical_option("India +91") == _canonical_option("India")


def test_a_substring_country_is_not_the_same_country() -> None:
    """The bug this exists to stop.

    Typing "India" and pressing Enter on the live form selected "British
    Indian Ocean Territory +246" - the first substring match - which
    would have submitted the wrong country and dialling code.
    """
    assert _canonical_option("British Indian Ocean Territory +246") != _canonical_option("India")


# --- Label matching -------------------------------------------------------


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("LinkedIn Profile", "linkedin"),
        ("Website", "portfolio"),
        ("GitHub", "github"),
        ("Country", "country"),
        ("Years of experience", "years_experience"),
    ],
)
def test_known_questions_map_to_profile_keys(label: str, expected: str) -> None:
    """Questions with an unambiguous answer are recognised."""
    assert _match_label(label) == expected


@pytest.mark.parametrize(
    "label",
    [
        "Why do you want to work here?",
        "Describe your management style",
        "What is your favourite product and why?",
        "",
    ],
)
def test_open_questions_are_not_guessed_at(label: str) -> None:
    """A question with no factual answer in the profile is left alone."""
    assert _match_label(label) is None


# --- Profile answers ------------------------------------------------------


def test_the_name_is_split_for_separate_fields() -> None:
    """Greenhouse asks for first and last name separately."""
    answers = _profile_answers(FakeProfile())
    assert answers["first_name"] == "Gaurav"
    assert answers["last_name"] == "Srivastava"


def test_whole_year_counts_have_no_decimal_point() -> None:
    """"18.0" typed into a form looks like a mistake."""
    assert _profile_answers(FakeProfile())["years_experience"] == "18"


def test_empty_profile_values_are_omitted() -> None:
    """A blank field is never filled with an empty string."""
    answers = _profile_answers(FakeProfile())
    assert "github" not in answers
    assert "portfolio" not in answers


# --- Planning -------------------------------------------------------------


def test_core_fields_are_planned() -> None:
    """The fields every Greenhouse form has get values."""
    plan = plan_for(
        [
            field("#first_name", "First Name", required=True),
            field("#email", "Email", FieldKind.EMAIL, required=True),
            field("#phone", "Phone", FieldKind.PHONE, required=True),
        ]
    )
    assert len(plan.entries) == 3
    assert not plan.unmapped


def test_the_resume_is_attached_when_one_exists(resume: Path) -> None:
    """The tailored resume is the file that gets uploaded."""
    plan = plan_for([field("#resume", "Attach", FieldKind.FILE)], resume_path=resume)
    assert plan.entries[0].value == str(resume)
    assert plan.entries[0].source == "tailored resume"


def test_a_missing_resume_leaves_the_upload_alone(tmp_path: Path) -> None:
    """A path that does not exist must not be handed to the browser."""
    plan = plan_for(
        [field("#resume", "Attach", FieldKind.FILE)], resume_path=tmp_path / "gone.pdf"
    )
    assert not plan.entries
    assert plan.unmapped


def test_the_cover_letter_slot_is_left_empty(resume: Path) -> None:
    """Attaching the resume as a cover letter is worse than attaching nothing."""
    plan = plan_for(
        [field("#cover_letter", "Attach", FieldKind.FILE)], resume_path=resume
    )
    assert not plan.entries
    assert plan.unmapped


def test_open_questions_are_left_for_the_user() -> None:
    """A question this tool cannot answer honestly is reported, not guessed."""
    plan = plan_for([field("#question_1", "Why do you want to join us?", required=True)])
    assert not plan.entries
    assert len(plan.required_unmapped) == 1


def test_the_captcha_field_itself_is_ignored() -> None:
    """The reCAPTCHA response box is never treated as a question."""
    plan = plan_for([field("#g-recaptcha-response-100000", "")])
    assert not plan.entries
    assert not plan.unmapped


# --- Blocking -------------------------------------------------------------


def test_a_captcha_blocks_submission() -> None:
    """This project does not solve CAPTCHAs, so their presence stops the run."""
    plan = plan_for([field("#email", "Email")], captcha_present=True)
    assert plan.blockers
    assert not plan.can_submit


def test_an_unfilled_required_field_blocks_submission() -> None:
    """Submitting an incomplete form wastes the application."""
    plan = plan_for([field("#question_1", "Why us?", required=True)])
    assert not plan.can_submit


def test_a_complete_form_without_a_captcha_could_submit() -> None:
    """The permissive case still has to be reachable, or the gate is useless."""
    plan = plan_for(
        [
            field("#first_name", "First Name", required=True),
            field("#email", "Email", FieldKind.EMAIL, required=True),
        ]
    )
    assert plan.can_submit


def test_optional_unmapped_fields_do_not_block() -> None:
    """A blank optional question is fine to leave."""
    plan = plan_for(
        [
            field("#email", "Email", required=True),
            field("#question_1", "Anything else?", required=False),
        ]
    )
    assert plan.can_submit
    assert plan.unmapped


def test_a_page_with_no_form_is_a_blocker() -> None:
    """Several companies point their board URL at a marketing page.

    Reporting "filled 0 of 0" as success would tell the user the form is
    ready when nothing was found at all, and send them to an empty
    browser window.
    """
    plan = plan_for([])
    assert plan.blockers
    assert not plan.can_submit
    assert "careers landing page" in plan.blockers[0]


# --- Voluntary self-identification ----------------------------------------


class FakeSelfId:
    gender = "Male"
    lgbtq = "No"
    disability = "No"
    veteran_status = ""
    ethnicity = ""


class ProfileWithSelfId(FakeProfile):
    self_identification = FakeSelfId()


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("I identify as", "gender"),
        ("Do you consider yourself a member of the LGBTQ+ Community", "lgbtq"),
        ("Disability/ Disabilities, if any", "disability"),
        ("If Yes, nature of Disability/ Disabilities", "disability_nature"),
        ("Veteran status", "veteran_status"),
    ],
)
def test_eeo_questions_are_recognised(label: str, expected: str) -> None:
    """The voluntary demographic questions map to profile keys."""
    assert _match_label(label) == expected


def test_eeo_answers_come_only_from_what_the_user_recorded() -> None:
    """These are never inferred.

    Guessing someone's gender from their name, or their disability status
    from anything at all, is not something this tool does. A blank in the
    profile stays a blank on the form.
    """
    with_data = _profile_answers(ProfileWithSelfId())
    assert with_data["gender"] == "Male"
    assert with_data["disability"] == "No"
    # Unrecorded ones are absent rather than guessed.
    assert "veteran_status" not in with_data
    assert "ethnicity" not in with_data


def test_a_profile_without_self_id_leaves_those_fields_alone() -> None:
    """The whole block is optional."""
    answers = _profile_answers(FakeProfile())
    assert "gender" not in answers
    assert "lgbtq" not in answers


def test_recorded_eeo_answers_are_planned() -> None:
    """Once recorded, they fill automatically on later applications."""
    plan = plan_for(
        [field("#q1", "I identify as", FieldKind.SELECT)], profile=ProfileWithSelfId()
    )
    assert plan.entries[0].value == "Male"
