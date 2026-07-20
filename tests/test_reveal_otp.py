"""Tests for apply-button reveal and application security codes."""

from __future__ import annotations

from datetime import timedelta

import pytest

from omen_jobs.core.clock import utcnow
from omen_jobs.otp import (
    SecurityCode,
    company_from_subject,
    extract_code,
    is_code_message,
    parse_messages,
    pick,
)
from omen_jobs.sites.forms.reveal import _APPLY_TEXT, _FORBIDDEN


# --- Which controls count as "apply" --------------------------------------


@pytest.mark.parametrize(
    "text", ["Apply", "Apply now", "Apply for this job", "Start your application"]
)
def test_apply_verbs_are_recognised(text: str) -> None:
    """The button that opens the form."""
    assert _APPLY_TEXT.match(text)


@pytest.mark.parametrize(
    "text",
    ["How to apply", "Applied filters", "Application process", "Apply filters", ""],
)
def test_lookalikes_are_not_clicked(text: str) -> None:
    """Anchored matching, so a heading about applying is not a button."""
    assert not _APPLY_TEXT.match(text)


@pytest.mark.parametrize("text", ["Submit application", "Confirm", "Finish"])
def test_submitting_controls_are_forbidden(text: str) -> None:
    """Clicking one of these would send the application."""
    assert _FORBIDDEN.search(text)


# --- Which messages carry a code ------------------------------------------


def test_a_trusted_sender_with_a_code_subject_qualifies() -> None:
    """Both conditions together identify an application code."""
    assert is_code_message(
        "no-reply@us.greenhouse-mail.io", "Security code for your application to Zenoti"
    )


def test_a_bank_one_time_password_is_ignored() -> None:
    """A code subject alone would match every OTP the user receives."""
    assert not is_code_message("alerts@mybank.com", "Your one-time password")


def test_an_ordinary_ats_email_is_ignored() -> None:
    """A trusted sender alone would match every rejection notice."""
    assert not is_code_message(
        "no-reply@us.greenhouse-mail.io", "Thank you for applying"
    )


# --- Pulling the code out -------------------------------------------------


def test_the_code_after_the_prompt_is_preferred() -> None:
    """Bodies also contain dates and ids that fit a bare pattern."""
    body = (
        "Hi Gaurav, Copy and paste this code into the security code field on "
        "your application: uLL7pUVW After you enter the code, resubmit. "
        "2026 Greenhouse 18 West 18th Street"
    )
    assert extract_code(body) == "uLL7pUVW"


def test_nothing_is_returned_when_no_code_is_present() -> None:
    """A guess here would be typed into a real application."""
    assert extract_code("Thank you for applying. We will be in touch.") == ""
    assert extract_code("") == ""


def test_the_employer_is_read_from_the_subject() -> None:
    """Used to check the code belongs to the application being filled."""
    assert company_from_subject("Security code for your application to Zenoti") == "Zenoti"


# --- Choosing which code to use -------------------------------------------


def code(minutes_old: float, company: str = "Zenoti") -> SecurityCode:
    return SecurityCode(
        code="ABC123",
        company=company,
        received=utcnow() - timedelta(minutes=minutes_old),
    )


def test_a_stale_code_is_refused() -> None:
    """Typing an expired code fails the application rather than helping."""
    assert pick([code(minutes_old=45)]) is None


def test_a_fresh_code_is_used() -> None:
    """The permissive case has to work or the feature is pointless."""
    assert pick([code(minutes_old=2)]) is not None


def test_another_employers_code_is_not_used() -> None:
    """A fresh code for a different company is still the wrong code."""
    assert pick([code(minutes_old=2, company="Degreed")], company="Zenoti") is None


def test_the_matching_employers_code_is_chosen() -> None:
    """With several fresh codes, the right employer's wins."""
    chosen = pick(
        [code(minutes_old=1, company="Degreed"), code(minutes_old=5, company="Zenoti")],
        company="Zenoti",
    )
    assert chosen is not None and chosen.company == "Zenoti"


def test_messages_parse_newest_first() -> None:
    """The most recent code is the one still valid."""
    messages = [
        {
            "sender": "no-reply@us.greenhouse-mail.io",
            "subject": "Security code for your application to Zenoti",
            "snippet": "paste this code: OLD12345",
            "date": (utcnow() - timedelta(minutes=10)).isoformat(),
        },
        {
            "sender": "no-reply@us.greenhouse-mail.io",
            "subject": "Security code for your application to Zenoti",
            "snippet": "paste this code: NEW67890",
            "date": (utcnow() - timedelta(minutes=1)).isoformat(),
        },
    ]
    codes = parse_messages(messages)
    assert codes[0].code == "NEW67890"


# --- Extension answer API -------------------------------------------------

from omen_jobs.web.api import answer_fields, parse_request  # noqa: E402


class _Addr:
    city, country, state = "Hyderabad", "India", "Telangana"


class _Personal:
    full_name, email, phone = "Gaurav Srivastava", "g@example.com", "+91600"
    address = _Addr()


class _Links:
    linkedin, github, portfolio = "https://li/in/g", "", ""


class _Screening:
    legally_authorized = "Yes"
    criminal_record = ""
    how_did_you_hear = "LinkedIn|Other"
    requires_sponsorship = related_to_employee = previously_employed = ""
    non_compete = acknowledgement = open_to_hybrid = open_to_onsite = ""
    work_status = current_company = current_title = ""


class _Profile:
    personal, links, screening = _Personal(), _Links(), _Screening()


def api_answer(fields, resume=""):
    return answer_fields(fields, profile=_Profile(), resume_path=resume)


def test_known_fields_are_answered() -> None:
    """The extension gets values for fields the profile covers."""
    out = api_answer([{"id": "1", "label": "First Name", "type": "text"}])
    assert out["answers"][0]["action"] == "fill"
    assert out["answers"][0]["value"] == "Gaurav"


def test_unknown_fields_are_skipped_with_a_reason() -> None:
    """A skipped field must say why, or it is silently left blank."""
    out = api_answer([{"id": "1", "label": "Describe your philosophy", "type": "textarea"}])
    answer = out["answers"][0]
    assert answer["action"] == "skip"
    assert answer["reason"]


def test_the_criminal_record_question_is_never_answered() -> None:
    """Recorded or not, this one goes to the user."""
    out = api_answer(
        [{"id": "1", "label": "Have you been convicted of a crime?",
          "type": "select", "options": ["Yes", "No"]}]
    )
    assert out["answers"][0]["action"] == "skip"
    assert "yours to answer" in out["answers"][0]["reason"]


def test_an_answer_absent_from_the_options_is_skipped() -> None:
    """The extension cannot select what the form does not offer."""
    out = api_answer(
        [{"id": "1", "label": "How did you hear about this posting?",
          "type": "select", "options": ["Carrier pigeon"]}]
    )
    assert out["answers"][0]["action"] == "skip"


def test_alternatives_match_whichever_option_exists() -> None:
    """One recorded answer covers differently-worded forms."""
    out = api_answer(
        [{"id": "1", "label": "How did you hear about this posting?",
          "type": "select", "options": ["Other", "Newspaper"]}]
    )
    assert out["answers"][0]["value"] == "Other"


def test_a_file_input_reports_the_resume_path() -> None:
    """Scripts cannot set a file input, so the path is handed back."""
    out = api_answer([{"id": "1", "label": "Resume", "type": "file"}], resume="C:/cv.pdf")
    assert out["answers"][0]["action"] == "attach_resume"
    assert out["answers"][0]["path"] == "C:/cv.pdf"


def test_a_malformed_request_yields_no_fields() -> None:
    """A bad body must not crash the server the extension depends on."""
    assert parse_request(b"not json") == []
    assert parse_request(b'{"fields": "nope"}') == []
