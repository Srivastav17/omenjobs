"""Tests for the pre-application review engine.

The structural half is where the value is: these are the checks that
catch a resume being sent with no phone number, a missing degree, or a
skills list stripped of the very terms the posting filters on.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from omen_jobs.ai.client import AIClient
from omen_jobs.ai.reviewer import ResumeReviewer
from omen_jobs.ai.tailor import ResumeTailor, TailoredResume, TailoredRole
from omen_jobs.documents.review import (
    MIN_SKILLS,
    Severity,
    master_skills,
    mentions,
    review_structure,
    split_skills,
)
from omen_jobs.models.job import Job, JobStatus

MASTER = """\
# Gaurav Srivastava

## Summary
Product leader with 18 years of experience.

## Experience

### Senior Product Manager
**iCIMS** · March 2025 - Present

- Orchestrate a $100M+ technical SaaS portfolio.

### Group Product Manager
**Safexpress** · December 2018 - December 2021

- Expanded ARR from Rs 15 crore to Rs 100 crore.

## Education

- **PGPPro** — Indian School of Business · July 2021

## Skills

**AI-First Prototyping:** Vibe Coding (Cursor, Replit, v0), LLM Integrations
(OpenAI APIs, Agent Frameworks), RAG + Vector DB, Prompt Engineering.

**Product & Data:** Technical Product Management, AI-driven Products, MLOps,
GCP (Google Cloud Platform), Data Warehousing, ETL Pipelines, AI Ethics,
Executive Communication, GTM Strategy, Product Lifecycle Management (PLM).
"""

RENDERED = """\
# Gaurav Srivastava

Hyderabad, India · you@example.com · +91 98765 43210 · linkedin.com/in/g

## Summary

A summary.

## Experience

### Senior Product Manager
**iCIMS** · March 2025 - Present

- Orchestrate a $100M+ technical SaaS portfolio.

## Education

- **PGPPro** — Indian School of Business

## Skills

Technical Product Management, MLOps
"""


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


class FakeProfile:
    personal = FakePersonal()
    links = FakeLinks()


def make_job(description: str = "") -> Job:
    """A posting with a controllable description."""
    return Job(
        site="greenhouse",
        external_id="1",
        title="Lead Product Manager",
        company="Zenoti",
        url="https://example.com/1",
        description=description or ("Own the AI roadmap. " * 12),
        status=JobStatus.EXTRACTED,
    )


def make_tailored(**overrides: Any) -> TailoredResume:
    """A tailored resume mirroring the master by default."""
    fields: dict[str, Any] = {
        "summary": "A summary.",
        "roles": [
            TailoredRole(
                company="iCIMS",
                title="Senior Product Manager",
                dates="March 2025 - Present",
                bullets=["Orchestrate a $100M+ technical SaaS portfolio.", "Led AI work."],
            ),
            TailoredRole(
                company="Safexpress",
                title="Group Product Manager",
                dates="December 2018 - December 2021",
                bullets=["Expanded ARR.", "Launched the planner."],
            ),
        ],
        "skills": master_skills(MASTER),
    }
    fields.update(overrides)
    return TailoredResume(**fields)


def run(tailored: TailoredResume, *, rendered: str = RENDERED, job: Job | None = None) -> Any:
    """Run the structural review with sensible defaults."""
    return review_structure(
        master_resume=MASTER,
        tailored=tailored,
        rendered_markdown=rendered,
        profile=FakeProfile(),
        job=job or make_job(),
    )


# --- Skill parsing --------------------------------------------------------


def test_grouped_skills_are_not_split_on_inner_commas() -> None:
    """"Vibe Coding (Cursor, Replit, v0)" is one skill, not four.

    Splitting naively invents phantom skills that then look missing from
    every tailored resume.
    """
    skills = split_skills("Vibe Coding (Cursor, Replit, v0), RAG + Vector DB")
    assert skills == ["Vibe Coding (Cursor, Replit, v0)", "RAG + Vector DB"]


def test_hard_wrapped_skills_are_rejoined() -> None:
    """A resume wrapped at 79 columns must not yield split fragments."""
    skills = split_skills("MLOps, GCP (Google Cloud\nPlatform), AI Ethics")
    assert "GCP (Google Cloud Platform)" in skills
    assert "Platform)" not in skills


def test_group_labels_are_stripped() -> None:
    """"AI-First Prototyping:" is a heading, not a skill."""
    skills = split_skills("**AI-First Prototyping:** Prompt Engineering, MLOps")
    assert skills == ["Prompt Engineering", "MLOps"]


def test_master_skills_reads_every_group() -> None:
    """Both labelled groups in the master are collected."""
    skills = master_skills(MASTER)
    assert "Prompt Engineering" in skills
    assert "GTM Strategy" in skills
    assert len(skills) >= 12


def test_mentions_matches_loose_phrasing() -> None:
    """A posting saying "go to market" matches "GTM Strategy"."""
    assert mentions("We need someone strong on MLOps pipelines.", "MLOps")
    assert not mentions("We need a designer.", "MLOps")


def test_mentions_does_not_match_merely_overlapping_phrases() -> None:
    """"Data Warehousing" must not match on the word "data" alone."""
    assert not mentions("You will use data daily.", "Data Warehousing")


# --- Contact --------------------------------------------------------------


def test_missing_phone_blocks_sending() -> None:
    """A resume nobody can reply to fails at the first hurdle."""
    rendered = RENDERED.replace("+91 98765 43210 · ", "")
    report = run(make_tailored(), rendered=rendered)
    assert any(f.category == "contact" for f in report.blocking)


def test_phone_matches_despite_formatting() -> None:
    """"+919876543210" and "+91 98765 43210" are the same number."""
    report = run(make_tailored())
    assert not [f for f in report.blocking if "phone" in f.message.lower()]


def test_missing_location_is_a_warning() -> None:
    """Recruiters filter on location, but its absence is not fatal."""
    rendered = RENDERED.replace("Hyderabad, India · ", "")
    report = run(make_tailored(), rendered=rendered)
    assert any("location" in f.message.lower() for f in report.warnings)


# --- Sections -------------------------------------------------------------


def test_a_missing_skills_section_blocks_sending() -> None:
    """With no skills section there is nothing to keyword-match."""
    rendered = RENDERED.split("## Skills")[0]
    report = run(make_tailored(), rendered=rendered)
    assert any(f.category == "sections" for f in report.blocking)


def test_missing_education_is_a_warning() -> None:
    """A dropped degree is a real loss, though not unsendable."""
    rendered = RENDERED.replace("## Education", "## Nothing")
    report = run(make_tailored(), rendered=rendered)
    assert any("degrees" in f.message.lower() for f in report.warnings)


# --- Experience -----------------------------------------------------------


def test_a_dropped_employer_is_reported() -> None:
    """A missing role leaves an unexplained gap in the timeline."""
    tailored = make_tailored(
        roles=[TailoredRole(company="iCIMS", title="Senior Product Manager", bullets=["x", "y"])]
    )
    report = run(tailored)
    assert any("Safexpress" in f.message for f in report.warnings)


def test_a_role_with_no_bullets_blocks_sending() -> None:
    """An empty role reads as padding."""
    tailored = make_tailored(
        roles=[
            TailoredRole(company="iCIMS", title="Senior Product Manager", bullets=[]),
            TailoredRole(company="Safexpress", title="Group Product Manager", bullets=["a"]),
        ]
    )
    report = run(tailored)
    assert any(f.category == "experience" for f in report.blocking)


def test_a_thin_recent_role_is_a_warning() -> None:
    """Recent work carries the most weight and should not be one line."""
    tailored = make_tailored(
        roles=[
            TailoredRole(company="iCIMS", title="Senior Product Manager", bullets=["only one"]),
            TailoredRole(company="Safexpress", title="Group Product Manager", bullets=["a", "b"]),
        ]
    )
    report = run(tailored)
    assert any("only 1 bullet" in f.message for f in report.warnings)


# --- Skills ---------------------------------------------------------------


def test_a_short_skills_list_is_flagged() -> None:
    """Too few skills clears very few keyword filters."""
    report = run(make_tailored(skills=["MLOps", "GTM Strategy"]))
    finding = next(f for f in report.warnings if f.category == "skills")
    assert str(MIN_SKILLS) in finding.fix


def test_untraceable_skills_block_sending() -> None:
    """A skill the master does not evidence is a claim that cannot be defended."""
    report = run(make_tailored(skills=[*master_skills(MASTER), "Kubernetes"]))
    assert any("Kubernetes" in f.message for f in report.blocking)


def test_dropped_skills_are_reported_but_do_not_block() -> None:
    """Filtering out a posting's requirement phrases is expected, not a defect."""
    tailored = make_tailored(dropped_skills=["Excellent communication skills"])
    report = run(tailored)
    assert report.is_ready
    assert any("Excellent communication" in f.message for f in report.suggestions)


def test_skills_the_posting_wants_and_the_master_has_must_survive() -> None:
    """The expensive mistake: dropping a match the filter will never see."""
    job = make_job("We need deep MLOps and GTM Strategy experience. " * 8)
    report = run(make_tailored(skills=["Technical Product Management"]), job=job)

    missing = [f for f in report.findings if "omits" in f.message]
    assert missing
    assert "MLOps" in missing[0].message
    assert report.jd_skill_coverage < 1.0


def test_full_coverage_reports_cleanly() -> None:
    """When every relevant skill survives, coverage is total."""
    job = make_job("We need MLOps and GTM Strategy. " * 8)
    report = run(make_tailored(), job=job)
    assert report.jd_skill_coverage == 1.0
    assert not [f for f in report.findings if "omits" in f.message]


def test_a_clean_resume_is_ready() -> None:
    """Nothing wrong means nothing blocking."""
    assert run(make_tailored()).is_ready


# --- Tailor-side filtering ------------------------------------------------


def stub_client(reply: Any) -> httpx.AsyncClient:
    """An httpx client returning a canned chat completion."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"choices": [{"message": {"content": json.dumps(reply)}}]}
        )

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


BASE_REPLY: dict[str, Any] = {
    "summary": "A summary.",
    "roles": [
        {
            "company": "iCIMS",
            "title": "Senior Product Manager",
            "dates": "March 2025 - Present",
            "bullets": ["Orchestrate a $100M+ portfolio."],
        }
    ],
    "skills": [],
    "tailoring_notes": [],
}


async def test_tailor_drops_skills_absent_from_the_master() -> None:
    """The model lifts requirement phrases from postings; they are removed.

    Without this the candidate claims "Excellent communication skills"
    because the posting asked for it, which is fabrication by copy-paste.
    """
    reply = {**BASE_REPLY, "skills": ["MLOps", "Excellent communication skills"]}
    tailor = ResumeTailor(
        AIClient(api_key="k", client=stub_client(reply)), model="m", master_resume=MASTER
    )
    result = await tailor.tailor(make_job())

    assert "Excellent communication skills" not in result.skills
    assert result.dropped_skills == ["Excellent communication skills"]


async def test_tailor_backfills_a_short_skills_list() -> None:
    """A model returning two skills must not leave the candidate with two."""
    reply = {**BASE_REPLY, "skills": ["MLOps", "GTM Strategy"]}
    tailor = ResumeTailor(
        AIClient(api_key="k", client=stub_client(reply)), model="m", master_resume=MASTER
    )
    result = await tailor.tailor(make_job())

    assert len(result.skills) >= 12
    # The model's own ordering leads; backfill follows.
    assert result.skills[0] == "MLOps"


async def test_tailor_canonicalises_skill_wording() -> None:
    """A loosely-worded skill is replaced with the master's own phrasing."""
    reply = {**BASE_REPLY, "skills": ["mlops"]}
    tailor = ResumeTailor(
        AIClient(api_key="k", client=stub_client(reply)), model="m", master_resume=MASTER
    )
    result = await tailor.tailor(make_job())
    assert "MLOps" in result.skills


# --- Editorial reviewer ---------------------------------------------------


async def test_reviewer_parses_findings() -> None:
    """A model reply becomes typed findings."""
    reply = {
        "findings": [
            {
                "severity": "warning",
                "category": "summary",
                "message": "The summary is generic.",
                "fix": "Name the industry.",
            }
        ],
        "overall": "Nearly ready.",
    }
    reviewer = ResumeReviewer(
        AIClient(api_key="k", client=stub_client(reply)), model="m", master_resume=MASTER
    )
    findings, overall = await reviewer.review(job=make_job(), rendered_markdown=RENDERED)

    assert len(findings) == 1
    assert findings[0].severity is Severity.WARNING
    assert overall == "Nearly ready."


async def test_reviewer_keeps_findings_with_an_unknown_severity() -> None:
    """Losing a real finding is worse than showing it at the wrong level."""
    reply = {
        "findings": [
            {"severity": "critical", "category": "x", "message": "Something.", "fix": ""}
        ],
        "overall": "",
    }
    reviewer = ResumeReviewer(
        AIClient(api_key="k", client=stub_client(reply)), model="m", master_resume=MASTER
    )
    findings, _ = await reviewer.review(job=make_job(), rendered_markdown=RENDERED)

    assert len(findings) == 1
    assert findings[0].severity is Severity.WARNING


async def test_reviewer_accepts_an_empty_verdict() -> None:
    """No findings is a valid answer, not an error."""
    reviewer = ResumeReviewer(
        AIClient(api_key="k", client=stub_client({"findings": [], "overall": "Ready."})),
        model="m",
        master_resume=MASTER,
    )
    findings, overall = await reviewer.review(job=make_job(), rendered_markdown=RENDERED)
    assert findings == []
    assert overall == "Ready."


def test_findings_sort_worst_first() -> None:
    """A long list has to lead with what matters."""
    report = run(
        make_tailored(skills=["MLOps"], dropped_skills=["Teamwork"]),
        rendered=RENDERED.split("## Skills")[0],
    )
    severities = [f.severity for f in report.sorted_findings()]
    assert severities == sorted(
        severities,
        key=lambda s: {Severity.BLOCKING: 0, Severity.WARNING: 1, Severity.SUGGESTION: 2}[s],
    )
