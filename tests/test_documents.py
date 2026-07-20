"""Tests for resume tailoring, fabrication detection, and PDF rendering.

The fabrication guard carries the most weight here. A resume claiming
experience the candidate cannot defend costs them an interview and their
credibility with that employer, so the tests cover both directions: real
invention must be caught, and legitimate rephrasing must not be.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from omen_jobs.ai.client import AIClient
from omen_jobs.ai.tailor import TAILOR_SCHEMA, ResumeTailor, TailoredResume, TailoredRole
from omen_jobs.core.exceptions import AIError
from omen_jobs.documents import guard, pdf
from omen_jobs.documents.service import DocumentService, extract_passthrough_sections
from omen_jobs.models.job import Job, JobStatus
from omen_jobs.storage.unit_of_work import UnitOfWork

MASTER = """\
# Gaurav Srivastava

## Summary
Product leader with 18 years of experience scaling ARR from Rs 15 crore to
Rs 100 crore across B2B SaaS.

## Experience

### Senior Product Manager
**iCIMS** - March 2025 - Present

- Orchestrate a $100M+ technical SaaS portfolio.
- Spearheaded the AI Copilot initiative, achieving 200+ installations.

### Group Product Manager
**Safexpress** - December 2018 - December 2021

- Expanded ARR from Rs 15 crore to Rs 100 crore.
- Launched the FSM-Root Planner, increasing efficiency by 35%.

## Skills
Product Management, GTM Strategy, MLOps
"""

GOOD_REPLY: dict[str, Any] = {
    "summary": "Product leader with 18 years scaling ARR from Rs 15 crore to Rs 100 crore.",
    "roles": [
        {
            "company": "iCIMS",
            "title": "Senior Product Manager",
            "dates": "March 2025 - Present",
            "bullets": ["Orchestrate a $100M+ technical SaaS portfolio."],
        }
    ],
    "skills": ["GTM Strategy", "Product Management"],
    "tailoring_notes": ["Led with portfolio work; dropped edtech bullets."],
}


def stub_client(reply: Any) -> httpx.AsyncClient:
    """An httpx client returning a canned chat completion."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"choices": [{"message": {"content": json.dumps(reply)}}]}
        )

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def make_job(**overrides: Any) -> Job:
    """A job with a description long enough to tailor against."""
    fields: dict[str, Any] = {
        "site": "greenhouse",
        "external_id": "1",
        "title": "Lead Product Manager",
        "company": "Zenoti",
        "location": "Hyderabad, India",
        "url": "https://example.com/1",
        "description": "Own the marketing product roadmap. " * 12,
        "status": JobStatus.EXTRACTED,
    }
    fields.update(overrides)
    return Job(**fields)


# --- Fabrication guard ----------------------------------------------------


def test_guard_passes_honest_rephrasing() -> None:
    """Rewording is the point of tailoring and must not be flagged."""
    tailored = TailoredResume(
        summary="Scaled ARR from Rs 15 crore to Rs 100 crore.",
        roles=[
            TailoredRole(
                company="iCIMS",
                title="Senior Product Manager",
                dates="March 2025 - Present",
                bullets=["Ran a $100M+ SaaS portfolio, prioritising by ROI."],
            )
        ],
        skills=["GTM Strategy"],
    )
    assert guard.check(MASTER, tailored).is_clean


def test_guard_catches_an_inflated_metric() -> None:
    """43% quietly becoming 60% is the failure this exists to stop."""
    tailored = TailoredResume(
        summary="Increased efficiency by 60%.",
        roles=[TailoredRole(company="iCIMS", title="Senior Product Manager")],
    )
    report = guard.check(MASTER, tailored)
    assert not report.is_clean
    assert "60%" in " ".join(report.invented_numbers)


def test_guard_catches_an_invented_employer() -> None:
    """A company the candidate never worked at is caught."""
    tailored = TailoredResume(
        roles=[TailoredRole(company="Google", title="Director of Product")]
    )
    report = guard.check(MASTER, tailored)
    assert not report.is_clean
    assert any("Google" in problem for problem in report.problems)


def test_guard_catches_an_upgraded_title() -> None:
    """Promoting Lead to VP is fabricating seniority."""
    tailored = TailoredResume(
        roles=[TailoredRole(company="iCIMS", title="VP of Product Engineering")]
    )
    assert not guard.check(MASTER, tailored).is_clean


def test_guard_ignores_formatting_differences() -> None:
    """"Rs 15 crore" and "15cr" are the same claim written two ways."""
    tailored = TailoredResume(
        summary="Grew ARR from 15cr to 100cr.",
        roles=[TailoredRole(company="Safexpress", title="Group Product Manager")],
    )
    assert guard.check(MASTER, tailored).is_clean


@pytest.mark.parametrize("text", ["B2B SaaS platform", "Web3 tooling", "B2C growth"])
def test_guard_does_not_read_numbers_inside_words(text: str) -> None:
    """"B2B" must not be read as "2 billion".

    This fired on the first real run and would have flagged every honest
    resume that mentioned B2B, training the user to ignore the warnings.
    """
    tailored = TailoredResume(
        summary=text, roles=[TailoredRole(company="iCIMS", title="Senior Product Manager")]
    )
    assert guard.check(MASTER, tailored).is_clean


def test_guard_reports_every_problem_together() -> None:
    """All findings surface at once, not one per run."""
    tailored = TailoredResume(
        summary="Delivered 97% growth and $500M revenue.",
        roles=[TailoredRole(company="Meta", title="VP Product")],
    )
    report = guard.check(MASTER, tailored)
    assert len(report.problems) >= 3


# --- Tailoring ------------------------------------------------------------


async def test_tailor_builds_a_resume() -> None:
    """A good reply becomes a structured tailored resume."""
    tailor = ResumeTailor(
        AIClient(api_key="k", client=stub_client(GOOD_REPLY)),
        model="gpt-4o-mini",
        master_resume=MASTER,
    )
    result = await tailor.tailor(make_job())

    assert result.roles[0].company == "iCIMS"
    # The model's ordering leads; the rest of the master's skills are
    # backfilled behind them, since a short list costs keyword matches.
    assert result.skills[:2] == ["GTM Strategy", "Product Management"]
    assert "MLOps" in result.skills
    assert result.tailoring_notes


async def test_tailor_refuses_a_job_with_no_description() -> None:
    """There is nothing to tailor against."""
    tailor = ResumeTailor(
        AIClient(api_key="k", client=stub_client(GOOD_REPLY)),
        model="m",
        master_resume=MASTER,
    )
    with pytest.raises(AIError):
        await tailor.tailor(make_job(description="short"))


async def test_tailor_refuses_to_emit_an_empty_resume() -> None:
    """A reply with no roles is unusable and must not reach a PDF."""
    tailor = ResumeTailor(
        AIClient(api_key="k", client=stub_client({**GOOD_REPLY, "roles": []})),
        model="m",
        master_resume=MASTER,
    )
    with pytest.raises(AIError):
        await tailor.tailor(make_job())


def test_markdown_output_has_the_expected_shape() -> None:
    """to_markdown emits what the PDF renderer parses."""
    resume = TailoredResume(
        summary="A summary.",
        roles=[
            TailoredRole(
                company="iCIMS", title="Senior PM", dates="2025 - Present", bullets=["Did work."]
            )
        ],
        skills=["GTM"],
    )
    markdown = resume.to_markdown(name="Gaurav Srivastava", contact="a@b.com")

    assert markdown.startswith("# Gaurav Srivastava")
    assert "## Summary" in markdown
    assert "### Senior PM" in markdown
    assert "**iCIMS**" in markdown
    assert "- Did work." in markdown


def test_tailor_schema_is_strict_mode_compatible() -> None:
    """Every property required, no extras: what OpenAI strict mode needs."""
    assert TAILOR_SCHEMA["additionalProperties"] is False
    assert set(TAILOR_SCHEMA["required"]) == set(TAILOR_SCHEMA["properties"])


# --- PDF rendering --------------------------------------------------------


@pytest.fixture
def rendered(tmp_path: Path) -> Path:
    """A rendered PDF of the master resume."""
    return pdf.render_markdown(MASTER, tmp_path / "out.pdf")


def test_pdf_is_written(rendered: Path) -> None:
    """A real PDF file lands on disk."""
    assert rendered.is_file()
    assert rendered.read_bytes().startswith(b"%PDF")


def test_pdf_text_layer_is_extractable(rendered: Path) -> None:
    """An ATS reads the text layer, so it has to survive rendering.

    Without this the resume can look perfect and still arrive at the
    employer as unparseable fragments.
    """
    pypdf = pytest.importorskip("pypdf")
    text = "\n".join(page.extract_text() for page in pypdf.PdfReader(str(rendered)).pages)

    assert "Gaurav Srivastava" in text
    assert "iCIMS" in text
    assert "$100M+" in text
    assert "EXPERIENCE" in text
    # Markdown syntax must not leak into the rendered document.
    assert "**" not in text
    assert "###" not in text


def test_pdf_substitutes_unrenderable_characters(tmp_path: Path) -> None:
    """Typographic characters degrade rather than vanish.

    The core PDF fonts render a missing glyph as nothing at all, so an
    unsubstituted rupee sign silently deletes itself from the salary line.
    """
    pypdf = pytest.importorskip("pypdf")
    source = "# Name\n\n## Summary\n\nGrew ARR to ₹100cr — a 3× rise.\n"
    out = pdf.render_markdown(source, tmp_path / "sub.pdf")
    text = "\n".join(page.extract_text() for page in pypdf.PdfReader(str(out)).pages)

    assert "Rs 100cr" in text
    assert "-" in text


def test_employer_and_dates_share_a_line(tmp_path: Path) -> None:
    """The meta line splits left/right rather than wrapping."""
    employer, dates = pdf._split_meta("**iCIMS** - March 2025 - Present")
    assert employer == "iCIMS"
    assert dates == "March 2025 - Present"


def test_a_plain_paragraph_is_not_treated_as_a_meta_line() -> None:
    """Only employer/date lines get the two-column treatment."""
    assert pdf._split_meta("Just a sentence.") == (None, "")
    assert pdf._split_meta("**Bold heading**") == (None, "")


# --- Document service -----------------------------------------------------


async def test_generate_writes_files_and_records_a_version(
    uow: UnitOfWork, tmp_path: Path, sample_profile: Any
) -> None:
    """Generation produces markdown, a PDF, and a database row."""
    job = uow.jobs.upsert(make_job())
    service = DocumentService(
        uow,
        ResumeTailor(
            AIClient(api_key="k", client=stub_client(GOOD_REPLY)),
            model="m",
            master_resume=MASTER,
        ),
        master_resume=MASTER,
        profile=sample_profile,
        output_dir=tmp_path,
    )

    result = await service.generate(job)

    assert result.markdown_path.is_file()
    assert result.pdf_path is not None and result.pdf_path.is_file()
    assert result.record.version == 1
    assert result.is_clean


async def test_regenerating_creates_a_new_version(
    uow: UnitOfWork, tmp_path: Path, sample_profile: Any
) -> None:
    """Nothing is overwritten.

    Months later the question "what exactly did I send them" has to stay
    answerable, so each regeneration is a new file and a new row.
    """
    job = uow.jobs.upsert(make_job())
    service = DocumentService(
        uow,
        ResumeTailor(
            AIClient(api_key="k", client=stub_client(GOOD_REPLY)),
            model="m",
            master_resume=MASTER,
        ),
        master_resume=MASTER,
        profile=sample_profile,
        output_dir=tmp_path,
    )

    first = await service.generate(job)
    second = await service.generate(job)

    assert second.record.version == 2
    assert first.markdown_path != second.markdown_path
    assert first.markdown_path.is_file(), "the earlier version must survive"


async def test_a_flagged_resume_is_still_written(
    uow: UnitOfWork, tmp_path: Path, sample_profile: Any
) -> None:
    """Fabrication is surfaced, not silently deleted.

    Discarding the file would hide the evidence; the user is shown the
    problems and decides.
    """
    fabricated = {
        **GOOD_REPLY,
        "summary": "Delivered 97% growth at Google.",
        "roles": [
            {"company": "Google", "title": "VP Product", "dates": "2020", "bullets": ["Led."]}
        ],
    }
    job = uow.jobs.upsert(make_job())
    service = DocumentService(
        uow,
        ResumeTailor(
            AIClient(api_key="k", client=stub_client(fabricated)),
            model="m",
            master_resume=MASTER,
        ),
        master_resume=MASTER,
        profile=sample_profile,
        output_dir=tmp_path,
    )

    result = await service.generate(job)

    assert not result.is_clean
    assert result.markdown_path.is_file()
    assert result.report.problems


def test_passthrough_sections_are_extracted() -> None:
    """Education, certifications, and awards are pulled out verbatim.

    The model is only asked for a summary, roles, and skills, so without
    this the tailored resume silently loses the candidate's degrees and
    credentials entirely.
    """
    master = MASTER + (
        "\n## Education\n\n- PGPPro - Indian School of Business - July 2021\n"
        "\n## Certifications\n\n- Executive Presence - ISB - December 2020\n"
        "\n## Awards & Honors\n\n- Brand Ambassador Award\n"
    )
    extracted = extract_passthrough_sections(master)

    assert "Indian School of Business" in extracted
    assert "Executive Presence" in extracted
    assert "Brand Ambassador Award" in extracted
    # Sections the model rewrites must not be duplicated in here.
    assert "## Experience" not in extracted
    assert "## Skills" not in extracted


def test_passthrough_rejoins_hard_wrapped_bullets() -> None:
    """A bullet wrapped across lines in the master becomes one line.

    The PDF renderer handles lines independently, so a continuation would
    otherwise render as its own unindented paragraph hanging below the
    bullet it belongs to.
    """
    master = (
        "## Certifications\n\n"
        "- Certificate in Full Stack Development - National Skill Development\n"
        "  Corporation\n"
    )
    extracted = extract_passthrough_sections(master)

    assert "National Skill Development Corporation" in extracted
    assert len([ln for ln in extracted.splitlines() if ln.strip()]) == 2


def test_passthrough_is_empty_when_there_is_nothing_to_carry() -> None:
    """A resume with no credentials sections yields nothing, not a crash."""
    assert extract_passthrough_sections(MASTER) == ""


def test_passthrough_reaches_the_rendered_markdown() -> None:
    """Carried sections appear in the final document, above skills."""
    resume = TailoredResume(
        summary="A summary.",
        roles=[TailoredRole(company="iCIMS", title="Senior PM", dates="2025")],
        skills=["GTM"],
    )
    markdown = resume.to_markdown(
        name="Gaurav Srivastava",
        contact="a@b.com",
        passthrough="## Education\n\n- PGPPro - ISB",
    )

    assert "## Education" in markdown
    assert "PGPPro" in markdown
    assert markdown.index("## Education") < markdown.index("## Skills")


async def test_generated_resume_keeps_education(
    uow: UnitOfWork, tmp_path: Path, sample_profile: Any
) -> None:
    """End to end: a degree in the master survives into the output."""
    master = MASTER + "\n## Education\n\n- PGPPro - Indian School of Business\n"
    job = uow.jobs.upsert(make_job())
    service = DocumentService(
        uow,
        ResumeTailor(
            AIClient(api_key="k", client=stub_client(GOOD_REPLY)),
            model="m",
            master_resume=master,
        ),
        master_resume=master,
        profile=sample_profile,
        output_dir=tmp_path,
    )

    result = await service.generate(job)
    written = result.markdown_path.read_text(encoding="utf-8")

    assert "Indian School of Business" in written


def test_filenames_are_human_recognisable() -> None:
    """The person attaching this to an email has to recognise it."""
    stem = DocumentService._filename_stem(make_job(), 2)
    assert stem == "resume-zenoti-lead-product-manager-v2"


def test_filenames_survive_awkward_titles() -> None:
    """Slashes and punctuation cannot produce an invalid path."""
    job = make_job(company="A/B Corp.", title="PM, Growth & Retention (Remote)")
    stem = DocumentService._filename_stem(job, 1)
    assert "/" not in stem and "\\" not in stem
    assert stem.startswith("resume-a-b-corp-")


# --- Template fidelity ----------------------------------------------------


def test_middot_survives_rendering(tmp_path: Path) -> None:
    """The template's bullet and separator glyph must not be substituted.

    U+00B7 exists in latin-1, so replacing it would swap out the exact
    character the source template uses.
    """
    pypdf = pytest.importorskip("pypdf")
    out = pdf.render_markdown("# N\n\n## Summary\n\n- One\n- Two\n", tmp_path / "b.pdf")
    text = "\n".join(p.extract_text() for p in pypdf.PdfReader(str(out)).pages)
    assert "·" in text


def test_credential_entries_split_into_title_and_detail() -> None:
    """Education and certification lines set as a bold name plus details."""
    title, detail = pdf._split_titled_entry(
        "**PGPPro** - Indian School of Business, Hyderabad · July 2021"
    )
    assert title == "PGPPro"
    assert detail.startswith("Indian School of Business")


def test_ordinary_bullets_are_not_split() -> None:
    """A prose bullet keeps its marker rather than becoming a heading."""
    assert pdf._split_titled_entry("Orchestrate a $100M+ portfolio.") == (None, "")


def test_contact_line_is_detected_by_content() -> None:
    """Centring is decided by what the line contains, not its position."""
    assert pdf._is_contact_line("Hyderabad · a@b.com · +91 900")
    assert not pdf._is_contact_line("Led the product roadmap.")
