"""Tests for the AI client and job analyzer.

No test makes a network call. The HTTP layer is replaced with a stub
transport, so what is exercised is the contract this project depends on:
a reply becomes a valid analysis, and a malformed reply fails loudly
rather than producing a confident wrong score.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from omen_jobs.ai.analyzer import ANALYSIS_SCHEMA, JobAnalyzer
from omen_jobs.ai.client import AIClient
from omen_jobs.core.exceptions import AIError
from omen_jobs.models.analysis import Recommendation
from omen_jobs.models.job import Job, JobStatus

GOOD_REPLY: dict[str, Any] = {
    "score": 78,
    "recommendation": "apply",
    "summary": "Strong product fit; the payments domain is new to you.",
    "strengths": ["18 years of product leadership", "AI product delivery"],
    "weaknesses": ["No stated payments compliance experience"],
    "missing_skills": ["PCI DSS"],
    "matched_keywords": ["roadmap", "stakeholder"],
}


def stub_client(
    reply: Any,
    *,
    status: int = 200,
    capture: list | None = None,
    raw: bool = False,
) -> httpx.AsyncClient:
    """An httpx client whose responses are canned.

    Args:
        reply: The message content, wrapped in a normal chat envelope.
        status: HTTP status to return.
        capture: If given, each request body is appended to it.
        raw: Send ``reply`` as the whole response body instead of wrapping
            it, which is how a malformed envelope is simulated.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if capture is not None:
            capture.append(json.loads(request.content))
        if raw:
            body = reply
        elif isinstance(reply, str):
            body = {"choices": [{"message": {"content": reply}}]}
        elif reply is None:
            body = {"choices": [{"message": {"content": None}}]}
        else:
            body = {"choices": [{"message": {"content": json.dumps(reply)}}]}
        return httpx.Response(status, json=body)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def make_job(**overrides: Any) -> Job:
    """A job with a description long enough to analyse."""
    fields: dict[str, Any] = {
        "site": "greenhouse",
        "external_id": "1",
        "title": "Senior Product Manager",
        "company": "Acme",
        "location": "Hyderabad, India",
        "url": "https://example.com/1",
        "description": "Own the roadmap for our payments platform. " * 10,
        "status": JobStatus.EXTRACTED,
    }
    fields.update(overrides)
    return Job(**fields)


@pytest.fixture
def resume() -> str:
    """A short stand-in resume."""
    return "# Gaurav Srivastava\n\n18 years of product leadership across SaaS."


# --- Client ---------------------------------------------------------------


async def test_client_returns_parsed_json() -> None:
    """A well-formed reply comes back as a dict."""
    client = AIClient(api_key="k", client=stub_client(GOOD_REPLY))
    result = await client.complete_json(model="gpt-4o-mini", system="s", user="u")
    assert result["score"] == 78


async def test_client_sends_strict_schema_for_openai() -> None:
    """OpenAI is asked to enforce the schema rather than us validating after."""
    sent: list[dict[str, Any]] = []
    client = AIClient(
        provider="openai", api_key="k", client=stub_client(GOOD_REPLY, capture=sent)
    )
    await client.complete_json(
        model="gpt-4o-mini", system="s", user="u", schema=ANALYSIS_SCHEMA
    )
    fmt = sent[0]["response_format"]
    assert fmt["type"] == "json_schema"
    assert fmt["json_schema"]["strict"] is True


async def test_client_falls_back_to_json_object_for_ollama() -> None:
    """Ollama has no strict schema mode, so plain JSON mode is used."""
    sent: list[dict[str, Any]] = []
    client = AIClient(
        provider="ollama",
        base_url="http://localhost:11434/v1",
        client=stub_client(GOOD_REPLY, capture=sent),
    )
    await client.complete_json(
        model="qwen3:4b", system="s", user="u", schema=ANALYSIS_SCHEMA
    )
    assert sent[0]["response_format"] == {"type": "json_object"}


async def test_client_rejects_non_json_content() -> None:
    """Prose where JSON was required is an error, not something to parse."""
    client = AIClient(api_key="k", client=stub_client("I think it's a good fit!"))
    with pytest.raises(AIError) as exc_info:
        await client.complete_json(model="m", system="s", user="u")
    assert "not valid JSON" in str(exc_info.value)


async def test_client_rejects_empty_content() -> None:
    """A null completion is surfaced rather than silently becoming {}."""
    client = AIClient(api_key="k", client=stub_client(None))
    with pytest.raises(AIError):
        await client.complete_json(model="m", system="s", user="u")


async def test_client_rejects_a_malformed_envelope() -> None:
    """A reply with no choices array is an error."""
    client = AIClient(api_key="k", client=stub_client({"unexpected": True}, raw=True))
    with pytest.raises(AIError):
        await client.complete_json(model="m", system="s", user="u")


async def test_client_does_not_retry_an_auth_failure() -> None:
    """A 401 never becomes valid by asking again."""
    calls: list[Any] = []
    client = AIClient(api_key="bad", client=stub_client(GOOD_REPLY, status=401, capture=calls))
    with pytest.raises(AIError) as exc_info:
        await client.complete_json(model="m", system="s", user="u")
    assert len(calls) == 1
    assert "401" in str(exc_info.value)


async def test_client_retries_a_rate_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """429 is retried, then reported honestly when it keeps failing."""
    import omen_jobs.ai.client as client_module

    async def no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(client_module, "_sleep", no_sleep)
    calls: list[Any] = []
    client = AIClient(
        api_key="k", max_retries=3, client=stub_client(GOOD_REPLY, status=429, capture=calls)
    )
    with pytest.raises(AIError):
        await client.complete_json(model="m", system="s", user="u")
    assert len(calls) == 3


# --- Analyzer -------------------------------------------------------------


async def test_analyzer_builds_a_valid_analysis(resume: str) -> None:
    """A good reply becomes a populated analysis tied to the job."""
    analyzer = JobAnalyzer(
        AIClient(api_key="k", client=stub_client(GOOD_REPLY)), model="m", resume=resume
    )
    job = make_job(id=7)
    analysis = await analyzer.analyze(job)

    assert analysis.job_id == 7
    assert analysis.score == 78
    assert analysis.recommendation is Recommendation.APPLY
    assert analysis.weaknesses == ["No stated payments compliance experience"]
    assert analysis.model_name == "m"
    # The content hash pins the analysis to the version of the posting
    # that was scored, so an edited description invalidates it.
    assert analysis.source_content_hash == job.compute_content_hash()


async def test_analyzer_refuses_a_job_with_no_description(resume: str) -> None:
    """Scoring an empty posting would produce confident nonsense."""
    analyzer = JobAnalyzer(
        AIClient(api_key="k", client=stub_client(GOOD_REPLY)), model="m", resume=resume
    )
    with pytest.raises(AIError):
        await analyzer.analyze(make_job(description="short"))


async def test_analyzer_clamps_an_out_of_range_score(resume: str) -> None:
    """A model that says 120 still meant "excellent"."""
    analyzer = JobAnalyzer(
        AIClient(api_key="k", client=stub_client({**GOOD_REPLY, "score": 120})),
        model="m",
        resume=resume,
    )
    assert (await analyzer.analyze(make_job())).score == 100


async def test_analyzer_derives_a_missing_recommendation(resume: str) -> None:
    """An absent or bogus verdict is derived from the score, not dropped."""
    reply = {**GOOD_REPLY, "score": 91, "recommendation": "definitely_yes"}
    analyzer = JobAnalyzer(
        AIClient(api_key="k", client=stub_client(reply)), model="m", resume=resume
    )
    assert (await analyzer.analyze(make_job())).recommendation is Recommendation.STRONG_APPLY


async def test_analyzer_rejects_a_reply_with_no_score(resume: str) -> None:
    """A missing score cannot be guessed and is an error."""
    reply = {k: v for k, v in GOOD_REPLY.items() if k != "score"}
    analyzer = JobAnalyzer(
        AIClient(api_key="k", client=stub_client(reply)), model="m", resume=resume
    )
    with pytest.raises(AIError):
        await analyzer.analyze(make_job())


async def test_analyzer_ignores_non_list_fields(resume: str) -> None:
    """A model returning a string where a list belongs does not crash."""
    reply = {**GOOD_REPLY, "strengths": "very strong", "missing_skills": None}
    analyzer = JobAnalyzer(
        AIClient(api_key="k", client=stub_client(reply)), model="m", resume=resume
    )
    analysis = await analyzer.analyze(make_job())
    assert analysis.strengths == []
    assert analysis.missing_skills == []


async def test_analyze_many_survives_one_failure(resume: str) -> None:
    """One unanalysable job must not cost the others their results."""
    analyzer = JobAnalyzer(
        AIClient(api_key="k", client=stub_client(GOOD_REPLY)), model="m", resume=resume
    )
    jobs = [make_job(id=1), make_job(id=2, description="too short"), make_job(id=3)]
    results = await analyzer.analyze_many(jobs)

    assert len(results) == 3
    assert results[0][1] is not None
    assert results[1][1] is None  # the short one
    assert results[2][1] is not None


async def test_prompt_includes_resume_and_job(resume: str) -> None:
    """The model is given both sides of the comparison."""
    sent: list[dict[str, Any]] = []
    analyzer = JobAnalyzer(
        AIClient(api_key="k", client=stub_client(GOOD_REPLY, capture=sent)),
        model="m",
        resume=resume,
    )
    await analyzer.analyze(make_job(title="Head of Product"))
    user_msg = sent[0]["messages"][1]["content"]
    assert "Gaurav Srivastava" in user_msg
    assert "Head of Product" in user_msg
    assert "Hyderabad" in user_msg


def test_schema_is_strict_mode_compatible() -> None:
    """OpenAI strict mode requires every property to be required.

    A schema that omits one is rejected at request time, which would fail
    every analysis rather than just degrading one.
    """
    assert ANALYSIS_SCHEMA["additionalProperties"] is False
    assert set(ANALYSIS_SCHEMA["required"]) == set(ANALYSIS_SCHEMA["properties"])
