"""Tests for resume-backed answering of application questions.

The refusals matter more than the answers. A question the resume cannot
support has to reach the user rather than receive a plausible guess,
because a guess becomes a claim they must defend in an interview.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from omen_jobs.ai.answerer import FormAnswerer, SuggestedAnswer
from omen_jobs.ai.client import AIClient

RESUME = """\
# Gaurav Srivastava

## Experience
### Senior Product Manager
**iCIMS**

- Orchestrate a $100M+ SaaS portfolio.
- Integrated LLM frameworks and MLOps.

## Skills
Data Warehousing, ETL Pipelines, Business Intelligence (BI) Dashboards, MLOps
"""


def stub(reply: Any) -> httpx.AsyncClient:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"choices": [{"message": {"content": json.dumps(reply)}}]}
        )

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def answerer(reply: Any) -> FormAnswerer:
    return FormAnswerer(
        AIClient(api_key="k", client=stub(reply)), model="m", resume=RESUME
    )


# --- Usability ------------------------------------------------------------


def test_an_answer_without_evidence_is_discarded() -> None:
    """Evidence is what makes recall distinguishable from invention.

    A model can claim anything is answerable; requiring it to quote the
    resume line is the part that can be checked.
    """
    assert not SuggestedAnswer(
        question="Q", answer="Yes", evidence="", answerable=True
    ).is_usable


def test_a_refusal_is_never_usable() -> None:
    """Refusing sends the question to the user, which is the point."""
    assert not SuggestedAnswer(
        question="Q", answer="Yes", evidence="resume says so", answerable=False
    ).is_usable


def test_an_answer_outside_the_offered_options_is_discarded() -> None:
    """Selecting something the form does not offer fails or picks wrong."""
    assert not SuggestedAnswer(
        question="Q",
        answer="Definitely",
        evidence="resume",
        answerable=True,
        options=["Yes", "No"],
    ).is_usable


def test_a_well_evidenced_answer_is_usable() -> None:
    """The permissive case has to be reachable or the gate is pointless."""
    assert SuggestedAnswer(
        question="Q",
        answer="Yes",
        evidence="Skills list includes BI Dashboards",
        answerable=True,
        options=["Yes", "No"],
    ).is_usable


# --- Round trip -----------------------------------------------------------


async def test_evidenced_answers_come_back_usable() -> None:
    """A question the resume supports is answered."""
    reply = {
        "answers": [
            {
                "question": "Do you have experience with BI tools?",
                "answerable": True,
                "answer": "Yes",
                "evidence": "Skills list includes Business Intelligence (BI) Dashboards",
            }
        ]
    }
    results = await answerer(reply).answer(
        [("Do you have experience with BI tools?", ["Yes", "No"])]
    )
    assert results[0].is_usable
    assert results[0].answer == "Yes"


async def test_unsupported_questions_are_returned_unanswered() -> None:
    """Salary expectations are not in anyone's resume."""
    reply = {
        "answers": [
            {
                "question": "What is your expected total annual compensation?",
                "answerable": False,
                "answer": "",
                "evidence": "The resume states no compensation expectation.",
            }
        ]
    }
    results = await answerer(reply).answer(
        [("What is your expected total annual compensation?", [])]
    )
    assert not results[0].is_usable
    assert "compensation" in results[0].evidence.lower()


async def test_a_question_the_model_ignored_is_still_returned() -> None:
    """Every question comes back, so none is silently dropped."""
    results = await answerer({"answers": []}).answer([("Anything?", [])])
    assert len(results) == 1
    assert not results[0].is_usable


async def test_no_questions_makes_no_call() -> None:
    """An empty form costs nothing."""
    assert await answerer({"answers": []}).answer([]) == []
