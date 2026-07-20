"""Tests for the answer API the browser extension calls."""

from __future__ import annotations

from omen_jobs.web.api import _match_option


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
