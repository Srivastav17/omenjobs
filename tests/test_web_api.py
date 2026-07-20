"""Tests for the answer API the browser extension calls."""

from __future__ import annotations

from omen_jobs.web.api import _match_option, answer_fields


class TestOptionMatching:
    """Matching a recorded answer to the options a form actually offers."""

    def test_exact_match_wins(self) -> None:
        assert _match_option(["Job Boards", "Other"], "Other") == "Other"

    def test_plural_option_matches_singular_answer(self) -> None:
        """Accenture offers "Job Boards"; the profile records "Job Board"."""
        assert _match_option(["From A Person", "Job Boards"], "Job Board") == "Job Boards"

    def test_singular_option_matches_plural_answer(self) -> None:
        assert _match_option(["Job Board"], "Job Boards") == "Job Board"

    def test_first_listed_alternative_wins(self) -> None:
        """The profile lists fallbacks in order of preference."""
        options = ["Job Boards", "LinkedIn"]
        assert _match_option(options, "LinkedIn|Job Board") == "LinkedIn"

    def test_absent_answer_returns_empty(self) -> None:
        """A near-miss must not be talked into a match."""
        assert _match_option(["Facebook", "Twitter"], "LinkedIn") == ""

    def test_unrelated_words_sharing_a_stem_do_not_match(self) -> None:
        assert _match_option(["Bus"], "Business") == ""


class TestNoAlternativesLeak:
    """A pipe-separated value must never reach a field verbatim.

    This happened on a real application: Accenture's Citizenship control
    reported no options, so the whole alternatives list was passed
    through and typed in as "India|Indian|Indian Citizen".
    """

    class _Profile:
        class screening:  # noqa: N801 - stands in for the pydantic model
            citizenship = "India|Indian|Indian Citizen"
            how_did_you_hear = "LinkedIn|Job Board"

    def _answer(self, label: str, options: list[str] | None = None) -> dict:
        import omen_jobs.web.api as api

        original = api.profile_answers
        api.profile_answers = lambda _profile: {
            "citizenship": "India|Indian|Indian Citizen",
            "how_did_you_hear": "LinkedIn|Job Board",
        }
        try:
            field = {"id": "1", "label": label, "options": options or []}
            return answer_fields([field], profile=None, resume_path="")["answers"][0]
        finally:
            api.profile_answers = original

    def test_first_alternative_used_when_no_options_offered(self) -> None:
        answer = self._answer("Citizenship")
        assert answer["value"] == "India"

    def test_no_answer_ever_contains_a_pipe(self) -> None:
        for label in ("Citizenship", "How did you hear about us?"):
            for options in ([], ["India", "LinkedIn"]):
                value = self._answer(label, options)["value"]
                assert "|" not in value, f"{label} leaked alternatives: {value!r}"

    def test_offered_option_still_wins_over_the_first_alternative(self) -> None:
        answer = self._answer("How did you hear about us?", ["Job Boards", "Other"])
        assert answer["value"] == "Job Boards"


class TestCaptchaRefused:
    """A CAPTCHA establishes that a person is present. Answering one
    defeats its only purpose, so it is never filled however it is worded.
    """

    import pytest

    @pytest.mark.parametrize(
        "label",
        ["Captcha", "Enter the captcha code", "Security code", "CAPTCHA *"],
    )
    def test_captcha_is_never_answered(self, label: str) -> None:
        field = {"id": "1", "label": label}
        answer = answer_fields([field], profile=None, resume_path="")["answers"][0]
        assert answer["action"] == "skip"
        assert not answer["value"]

    def test_captcha_detected_by_field_name_not_just_label(self) -> None:
        field = {"id": "captcha_input", "label": "Code"}
        answer = answer_fields([field], profile=None, resume_path="")["answers"][0]
        assert answer["action"] == "skip"
