"""Tests for site plugins, payload parsing, and search filtering.

Every payload here is a trimmed copy of a real API response, so a change
in how the code reads them fails loudly. No test touches the network: the
JSON client is replaced with a stub that serves canned responses.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from omen_jobs.core.clock import utcnow
from omen_jobs.core.exceptions import SiteError
from omen_jobs.models.job import JobStatus, WorkMode
from omen_jobs.sites.ashby import AshbyPlugin
from omen_jobs.sites.base import SearchCriteria
from omen_jobs.sites.greenhouse import GreenhousePlugin
from omen_jobs.sites.http import epoch_ms_to_utc, html_to_text, iso_to_utc
from omen_jobs.sites.lever import LeverPlugin
from omen_jobs.sites.registry import available_sites, build_plugin


class StubClient:
    """Serves canned JSON keyed by URL substring, recording every call."""

    def __init__(self, responses: dict[str, Any], *, fail: set[str] | None = None) -> None:
        self._responses = responses
        self._fail = fail or set()
        self.requested: list[str] = []

    async def get_json(self, url: str, *, site: str) -> Any:
        self.requested.append(url)
        for token in self._fail:
            if token in url:
                raise SiteError("stub failure", site=site, url=url)
        for token, payload in self._responses.items():
            if token in url:
                return payload
        raise SiteError("no stub response", site=site, url=url)

    async def close(self) -> None:
        return None


def _recent_iso() -> str:
    """An ISO timestamp inside the default freshness window."""
    return (utcnow() - timedelta(days=2)).isoformat()


def _recent_epoch_ms() -> int:
    """A millisecond epoch timestamp inside the freshness window."""
    return int((utcnow() - timedelta(days=2)).timestamp() * 1000)


GREENHOUSE_PAYLOAD: dict[str, Any] = {
    "jobs": [
        {
            "id": 7954688,
            "title": "Backend Engineer, Core",
            "company_name": "Stripe",
            "location": {"name": "Bengaluru, India"},
            "absolute_url": "https://stripe.com/jobs?gh_jid=7954688",
            # Greenhouse double-escapes its HTML; that is the point here.
            "content": "&lt;p&gt;Build &amp;amp; scale APIs.&lt;/p&gt;&lt;ul&gt;"
            "&lt;li&gt;Python&lt;/li&gt;&lt;li&gt;Postgres&lt;/li&gt;&lt;/ul&gt;"
            + ("&lt;p&gt;More detail about the role.&lt;/p&gt;" * 6),
            "first_published": _recent_iso(),
            "updated_at": _recent_iso(),
        }
    ]
}

LEVER_PAYLOAD: list[dict[str, Any]] = [
    {
        "id": "41468aca-c1c2-4a7b-aec8-f499e64b6d1e",
        "text": "Senior Backend Engineer",
        "categories": {"location": "Bengaluru, India", "department": "Engineering"},
        "hostedUrl": "https://jobs.lever.co/acme/41468aca",
        "descriptionPlain": "We need a backend engineer. " * 8,
        "additionalPlain": "Requirements: Python, SQL. " * 4,
        "createdAt": _recent_epoch_ms(),
        "workplaceType": "remote",
        "salaryRange": {"currency": "USD", "min": 88075, "max": 132113},
    }
]

ASHBY_PAYLOAD: dict[str, Any] = {
    "apiVersion": "1",
    "jobs": [
        {
            "id": "34413f8d-26bf-4bbc-8ade-eb309a0e2245",
            "title": "Backend Engineer",
            "location": "Remote (India)",
            "jobUrl": "https://jobs.ashbyhq.com/acme/34413f8d",
            "descriptionPlain": "Backend work on our platform. " * 8,
            "publishedAt": _recent_iso(),
            "isListed": True,
            "isRemote": True,
            "workplaceType": "Remote",
        },
        {
            # Unlisted: a draft or internal role, must never be returned.
            "id": "unlisted-1",
            "title": "Backend Engineer, Secret",
            "location": "Remote",
            "jobUrl": "https://jobs.ashbyhq.com/acme/unlisted-1",
            "descriptionPlain": "Should not appear. " * 10,
            "publishedAt": _recent_iso(),
            "isListed": False,
        },
    ],
}


@pytest.fixture
def criteria() -> SearchCriteria:
    """Criteria matching the sample payloads."""
    return SearchCriteria(
        keywords=("backend",),
        # "India" is listed alongside the city because a posting advertised
        # as "Remote (India)" states a region, and the region filter
        # compares against exactly what the user configured.
        locations=("Bengaluru", "India"),
        posted_within_days=30,
        max_results=50,
    )


# --- HTML and timestamp helpers ------------------------------------------


def test_html_to_text_unescapes_and_keeps_list_structure() -> None:
    """Greenhouse's double-escaped HTML becomes readable bulleted text."""
    text = html_to_text("&lt;p&gt;Intro&lt;/p&gt;&lt;ul&gt;&lt;li&gt;Python&lt;/li&gt;&lt;/ul&gt;")
    assert "<" not in text and "&lt;" not in text
    assert "Intro" in text
    assert "- Python" in text


def test_html_to_text_drops_scripts_and_normalises_entities() -> None:
    """Script bodies never reach the description, and entities resolve."""
    text = html_to_text("<p>Pay &amp; perks</p><script>alert('x')</script>")
    assert "Pay & perks" in text
    assert "alert" not in text


def test_html_to_text_handles_empty_input() -> None:
    """Missing markup yields an empty string, not a crash."""
    assert html_to_text("") == ""


def test_iso_to_utc_normalises_naive_and_offset_timestamps() -> None:
    """Everything becomes aware UTC, so quota arithmetic stays sound."""
    naive = iso_to_utc("2026-05-01T10:00:00")
    offset = iso_to_utc("2026-05-01T10:00:00-04:00")
    assert naive is not None and naive.tzinfo is not None
    assert offset is not None and offset.utcoffset().total_seconds() == 0
    assert offset.hour == 14
    assert iso_to_utc("not a date") is None
    assert iso_to_utc(None) is None


def test_epoch_ms_rejects_nonsense() -> None:
    """A zero or non-numeric epoch is unusable rather than 1970."""
    assert epoch_ms_to_utc(0) is None
    assert epoch_ms_to_utc("nope") is None
    assert epoch_ms_to_utc(1779920530389) is not None


# --- Parsing --------------------------------------------------------------


async def test_greenhouse_maps_a_posting(criteria: SearchCriteria) -> None:
    """A Greenhouse posting maps onto a complete, extracted job."""
    plugin = GreenhousePlugin(["stripe"], client=StubClient({"stripe": GREENHOUSE_PAYLOAD}))
    jobs = await plugin.search(criteria)

    assert len(jobs) == 1
    job = jobs[0]
    assert job.site == "greenhouse"
    assert job.external_id == "7954688"
    assert job.company == "Stripe"
    assert job.location == "Bengaluru, India"
    assert "Build & scale APIs." in job.description
    assert "- Python" in job.description
    # A description arrives with the listing, so the job is already extracted.
    assert job.status is JobStatus.EXTRACTED
    assert job.content_hash


async def test_lever_reads_title_salary_and_workplace(criteria: SearchCriteria) -> None:
    """Lever's structured fields are used rather than inferred."""
    plugin = LeverPlugin(["acme"], client=StubClient({"acme": LEVER_PAYLOAD}))
    jobs = await plugin.search(criteria)

    assert len(jobs) == 1
    job = jobs[0]
    # Lever calls the title "text"; reading "title" would silently fail.
    assert job.title == "Senior Backend Engineer"
    assert job.work_mode is WorkMode.REMOTE
    assert job.salary_min == 88075
    assert job.salary_max == 132113
    assert job.salary_currency == "USD"
    # Both description halves are kept: summary plus requirements.
    assert "backend engineer" in job.description.lower()
    assert "Requirements" in job.description


async def test_ashby_skips_unlisted_postings(criteria: SearchCriteria) -> None:
    """Drafts and internal roles are never returned."""
    plugin = AshbyPlugin(["acme"], client=StubClient({"acme": ASHBY_PAYLOAD}))
    jobs = await plugin.search(criteria)

    assert len(jobs) == 1
    assert jobs[0].external_id == "34413f8d-26bf-4bbc-8ade-eb309a0e2245"
    assert all("Secret" not in job.title for job in jobs)


async def test_malformed_entries_do_not_lose_the_whole_board(
    criteria: SearchCriteria,
) -> None:
    """One broken posting must not discard its healthy neighbours."""
    payload = {
        "jobs": [
            "not a dict",
            {"id": None, "title": "No id"},
            {"id": 1, "title": "", "absolute_url": "https://x"},
            GREENHOUSE_PAYLOAD["jobs"][0],
        ]
    }
    plugin = GreenhousePlugin(["acme"], client=StubClient({"acme": payload}))
    jobs = await plugin.search(criteria)
    assert len(jobs) == 1


async def test_unexpected_payload_shape_yields_nothing(criteria: SearchCriteria) -> None:
    """A payload of the wrong type is empty, not an exception."""
    plugin = GreenhousePlugin(["acme"], client=StubClient({"acme": ["wrong shape"]}))
    assert await plugin.search(criteria) == []


# --- Board polling behaviour ---------------------------------------------


async def test_boards_are_polled_and_results_merged(criteria: SearchCriteria) -> None:
    """Every configured board is fetched and the results combined."""
    stub = StubClient({"one": GREENHOUSE_PAYLOAD, "two": GREENHOUSE_PAYLOAD})
    plugin = GreenhousePlugin(["one", "two"], client=stub)
    jobs = await plugin.search(criteria)

    assert len(stub.requested) == 2
    # Both boards return the same posting id, so dedup collapses them.
    assert len(jobs) == 1


async def test_a_failing_board_does_not_sink_the_others(
    criteria: SearchCriteria,
) -> None:
    """A dead board is skipped; the healthy one still returns jobs."""
    stub = StubClient({"good": GREENHOUSE_PAYLOAD}, fail={"dead"})
    plugin = GreenhousePlugin(["dead", "good"], client=stub)
    jobs = await plugin.search(criteria)
    assert len(jobs) == 1


async def test_search_without_boards_explains_itself(criteria: SearchCriteria) -> None:
    """An empty board list is a config mistake with an actionable message."""
    plugin = GreenhousePlugin([], client=StubClient({}))
    with pytest.raises(SiteError) as exc_info:
        await plugin.search(criteria)
    assert "boards" in str(exc_info.value).lower()


async def test_max_results_caps_the_return(criteria: SearchCriteria) -> None:
    """The per-site cap is honoured."""
    many = {
        "jobs": [
            {**GREENHOUSE_PAYLOAD["jobs"][0], "id": i, "title": f"Backend Engineer {i}"}
            for i in range(20)
        ]
    }
    plugin = GreenhousePlugin(["acme"], client=StubClient({"acme": many}))
    jobs = await plugin.search(replace(criteria, max_results=5))
    assert len(jobs) == 5


async def test_a_zero_id_posting_is_not_dropped(criteria: SearchCriteria) -> None:
    """Id 0 is a valid identifier, not a missing one."""
    payload = {"jobs": [{**GREENHOUSE_PAYLOAD["jobs"][0], "id": 0}]}
    plugin = GreenhousePlugin(["acme"], client=StubClient({"acme": payload}))
    jobs = await plugin.search(criteria)
    assert len(jobs) == 1
    assert jobs[0].external_id == "0"


# --- Filtering ------------------------------------------------------------


async def test_stale_postings_are_filtered_out(criteria: SearchCriteria) -> None:
    """A posting older than the window is dropped."""
    old = {
        "jobs": [
            {
                **GREENHOUSE_PAYLOAD["jobs"][0],
                "first_published": (utcnow() - timedelta(days=400)).isoformat(),
                "updated_at": (utcnow() - timedelta(days=400)).isoformat(),
            }
        ]
    }
    plugin = GreenhousePlugin(["acme"], client=StubClient({"acme": old}))
    assert await plugin.search(criteria) == []


def test_undated_postings_are_kept() -> None:
    """No date means keep it: some boards simply omit the field."""
    assert SearchCriteria(posted_within_days=1).is_fresh(None)


def test_naive_timestamps_do_not_raise() -> None:
    """A naive datetime is treated as UTC rather than crashing on compare."""
    from datetime import datetime

    recent = datetime.now().replace(microsecond=0)
    assert SearchCriteria(posted_within_days=30).is_fresh(recent)


@pytest.mark.parametrize(
    "location",
    [
        "Remote - US",
        "Remote, United States",
        "Remote-EMEA",
        "Remote, Canada; Remote, US",
        "MX-Mexico-Remote",
        "Remote, Turkey",
        "Remote, Ireland",
        "Remote-Iberia",
    ],
)
def test_region_locked_remote_is_rejected(location: str) -> None:
    """A US-only remote role is not open to someone based in India.

    Treating every remote posting as a match filled the database with
    roles that could not be applied to without work authorisation
    elsewhere.
    """
    india = SearchCriteria(locations=("Hyderabad", "Bengaluru", "India", "Remote"))
    assert not india.matches_location(location)


@pytest.mark.parametrize(
    "location",
    ["Remote", "Remote Global", "Remote - India", "Hyderabad, Telangana, India"],
)
def test_reachable_locations_are_accepted(location: str) -> None:
    """Regionless remote, matching-region remote, and home cities pass."""
    india = SearchCriteria(locations=("Hyderabad", "Bengaluru", "India", "Remote"))
    assert india.matches_location(location)


def test_remote_in_the_user_list_is_a_mode_not_a_region() -> None:
    """"Remote" configured as a location must not match every remote job.

    It is a work mode. Left in the region comparison it substring-matched
    "Remote - US" and defeated the whole check.
    """
    criteria = SearchCriteria(locations=("India", "Remote"))
    assert not criteria.matches_location("Remote - US")
    assert criteria.matches_location("Remote - India")


def test_keywords_match_the_title_not_the_description() -> None:
    """An engineering role that merely mentions a PM must not match.

    Nearly every engineering description says "work with the product
    manager", so matching the body turned a PM search into a search for
    jobs that sit next to one.
    """
    criteria = SearchCriteria(keywords=("Product Manager",))
    body = "You will partner with the Product Manager and design daily."
    assert not criteria.matches_keyword("Staff Software Engineer", body)
    assert not criteria.matches_keyword("Quality Analyst", body)
    assert criteria.matches_keyword("Senior Product Manager", "")


def test_empty_filters_match_everything() -> None:
    """An unset filter means "no filter", not "match nothing"."""
    wide = SearchCriteria()
    assert wide.matches_keyword("anything")
    assert wide.matches_location("Reykjavik")


def test_regionless_remote_passes_any_location_filter() -> None:
    """Remote with no region stated is open to anyone and passes.

    A region-locked remote posting is a different case and is covered by
    ``test_region_locked_remote_is_rejected``.
    """
    picky = SearchCriteria(locations=("Bengaluru",))
    assert picky.matches_location("Remote")
    assert picky.matches_location("Remote Global")
    assert not picky.matches_location("Remote (US)")
    assert not picky.matches_location("Warsaw, Poland")


async def test_blocked_companies_are_excluded(criteria: SearchCriteria) -> None:
    """A blocked employer never reaches the database."""
    blocking = SearchCriteria(
        keywords=criteria.keywords,
        locations=criteria.locations,
        blocked_companies=("stripe",),
    )
    plugin = GreenhousePlugin(["stripe"], client=StubClient({"stripe": GREENHOUSE_PAYLOAD}))
    assert await plugin.search(blocking) == []


# --- Registry -------------------------------------------------------------


def test_registry_lists_the_implemented_sites() -> None:
    """The ATS plugins plus LinkedIn are available."""
    assert available_sites() == ["ashby", "greenhouse", "lever", "linkedin"]


def test_building_a_planned_site_explains_the_gap(settings: Any) -> None:
    """An unimplemented site says why, rather than "unknown site"."""
    with pytest.raises(SiteError) as exc_info:
        build_plugin("naukri", settings)
    assert "not implemented" in str(exc_info.value).lower()


def test_linkedin_is_not_board_based(settings: Any) -> None:
    """LinkedIn has a search index, so it needs no company board list."""
    plugin = build_plugin("linkedin", settings)
    assert not plugin.capabilities.board_based
    assert not plugin.capabilities.needs_login


def test_building_an_unknown_site_lists_the_options(settings: Any) -> None:
    """A typo names what is actually available."""
    with pytest.raises(SiteError) as exc_info:
        build_plugin("monster", settings)
    assert "greenhouse" in str(exc_info.value)
