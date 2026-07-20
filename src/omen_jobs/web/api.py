"""Answer API for the browser extension.

The extension runs inside the user's own logged-in browser, so it reaches
forms this project cannot: Workday, iCIMS, Greenhouse behind a candidate
account, anything requiring a sign-in. It sends the labels it found; this
answers them.

All the judgement stays here rather than in the extension. The extension
is a pair of hands - it scans and types - and every decision about what a
field means and whether it can be answered honestly is made by the same
code that runs the CLI. That means one place to fix a mis-mapping, and no
second implementation of the rule that a question with no recorded answer
is left blank.
"""

from __future__ import annotations

import json
from typing import Any

from omen_jobs.core.logging import get_logger
from omen_jobs.sites.forms.generic import (
    _QUESTION,
    _VALUE_KEYS,
    match_key,
    profile_answers,
)

log = get_logger(__name__)

# Keys the extension must never receive a value for, however the form
# words the question. These are the user's to answer.
NEVER_ANSWERED = frozenset({"criminal_record", "cover_letter"})


def answer_fields(
    fields: list[dict[str, Any]],
    *,
    profile: Any,
    resume_path: str = "",
) -> dict[str, Any]:
    """Answer a batch of form fields sent by the extension.

    Args:
        fields: Mappings with ``label``, and optionally ``options``,
            ``type``, ``id``, and ``required``.
        profile: The user profile.
        resume_path: Absolute path to the resume, for file inputs.

    Returns:
        A payload with one entry per field: the value to enter, or a
        reason it was left alone.
    """
    answers = profile_answers(profile)
    results: list[dict[str, Any]] = []

    for field in fields:
        label = str(field.get("label") or "").strip()
        options = [str(o) for o in (field.get("options") or [])]
        field_type = str(field.get("type") or "").lower()

        if field_type == "file":
            results.append(
                {
                    "id": field.get("id", ""),
                    "label": label,
                    "value": "",
                    "action": "attach_resume" if resume_path else "skip",
                    "reason": "" if resume_path else "no tailored resume available",
                    "path": resume_path,
                }
            )
            continue

        # A CAPTCHA exists to establish that a person is present. The CLI
        # already refuses them; the extension had no such guard, and the
        # only reason it never filled one is that no pattern happened to
        # match. That is luck, not a rule. This makes it a rule.
        identity = f"{label} {field.get('id', '')} {field.get('name', '')}".lower()
        if "captcha" in identity or "security code" in identity:
            results.append(
                {
                    "id": field.get("id", ""),
                    "label": label,
                    "value": "",
                    "action": "skip",
                    "reason": "CAPTCHA - type this one yourself",
                    "final": True,
                }
            )
            continue

        key = match_key(label, str(field.get("id") or ""), str(field.get("name") or ""))

        # A phone field that offers a fixed list of choices is the country
        # code picker sitting beside the number, not the number itself.
        # Keka labels the pair "Mobile Phone" and leaves the picker
        # unlabelled, so it was matched as the phone and handed the whole
        # "+91 98765 43210" - which matches no option, so it stayed empty
        # and the application would not submit.
        if key == "phone" and options:
            key = "phone_country_code"

        if key is None or key in NEVER_ANSWERED:
            results.append(
                {
                    "id": field.get("id", ""),
                    "label": label,
                    "value": "",
                    "action": "skip",
                    "reason": (
                        "this question is yours to answer"
                        if key in NEVER_ANSWERED
                        else "no recorded answer for this question"
                    ),
                    "final": key in NEVER_ANSWERED,
                }
            )
            continue

        # A yes/no question that mentions a value must not be answered
        # with that value. "Are you willing to relocate to Hyderabad?"
        # maps to a location key and was answered "Hyderabad, India".
        #
        # The CLI has had this guard for a while; the extension never
        # did, despite this module claiming the judgement lives in one
        # place. It did not, and a real form found the gap.
        if key in _VALUE_KEYS and _QUESTION.search(label):
            results.append(
                {
                    "id": field.get("id", ""),
                    "label": label,
                    "value": "",
                    "action": "skip",
                    "reason": "a yes/no question, not a request for this value",
                }
            )
            continue

        value = answers.get(key, "")
        if not value:
            results.append(
                {
                    "id": field.get("id", ""),
                    "label": label,
                    "value": "",
                    "action": "skip",
                    "reason": f"nothing recorded for {key}",
                }
            )
            continue

        # A salary field can name its own unit. "Current CTC in LPA"
        # wants 43, not 4,300,000 - filling the rupee figure into a
        # lakhs box overstates the number by a factor of 100,000, and
        # nothing on the form would show that it is wrong.
        if key in ("current_salary", "expected_salary"):
            value = _in_stated_unit(label, value)

        # A pipe-separated value is an internal list of alternative
        # wordings, not an answer. It must never reach a field verbatim:
        # Accenture's Citizenship box accepted free text and received
        # "India|Indian|Indian Citizen" on a real application, because a
        # custom dropdown reported no options and the whole string was
        # passed straight through. The first alternative is the intended
        # answer; the rest exist only to match other forms' wording.
        chosen = value.split("|")[0].strip()

        # For a fixed list, only offer a value the form actually has.
        # The extension cannot select something that is not there, and
        # guessing the nearest option is how wrong answers get submitted.
        if options:
            chosen = _match_option(options, value)
            if not chosen:
                results.append(
                    {
                        "id": field.get("id", ""),
                        "label": label,
                        "value": "",
                        "action": "skip",
                        "reason": f"recorded answer is not among the options offered",
                    }
                )
                continue

        results.append(
            {
                "id": field.get("id", ""),
                "label": label,
                "value": chosen,
                "action": "fill",
                "reason": "",
                "key": key,
            }
        )

    filled = sum(1 for r in results if r["action"] in ("fill", "attach_resume"))
    log.info("api.answered", fields=len(fields), filled=filled)
    return {"answers": results, "filled": filled, "total": len(fields)}


async def answer_with_resume(
    payload: dict[str, Any],
    *,
    answerer: Any,
    job: Any = None,
) -> dict[str, Any]:
    """Send whatever the rules could not map to the resume-backed answerer.

    This is what the CLI does, and without it the extension only ever
    gets the fixed profile fields - so an open question the resume
    genuinely answers ("do you have experience with X?") comes back
    blank in the browser while the CLI fills it.

    An answer the model could not evidence stays skipped, with the
    model's own reason replacing the rules' one, so the user is told why
    rather than just that.

    Args:
        payload: The result of :func:`answer_fields`.
        answerer: A :class:`FormAnswerer`.
        job: The posting, for context.

    Returns:
        The payload with model answers merged in.
    """
    askable = [
        entry
        for entry in payload["answers"]
        if entry["action"] == "skip"
        # A deliberate refusal is final. Matching on the reason text
        # meant a new refusal - the CAPTCHA guard - was not recognised
        # as one, so its question went to the model anyway and came back
        # with the model's reason in place of the refusal.
        and not entry.get("final")
        and len(entry.get("label", "")) > 8
    ]
    if not askable:
        return payload

    questions = [(entry["label"], entry.get("options", [])) for entry in askable]
    try:
        suggestions = await answerer.answer(questions, job=job)
    except Exception as exc:  # a model failure must not lose the rule answers
        log.warning("api.answerer_failed", error=str(exc))
        return payload

    by_label = {s.question: s for s in suggestions}
    added = 0
    for entry in askable:
        suggestion = by_label.get(entry["label"])
        if suggestion is None:
            continue
        if suggestion.is_usable:
            entry["action"] = "fill"
            entry["value"] = suggestion.answer
            entry["reason"] = ""
            entry["source"] = "resume"
            added += 1
        elif suggestion.evidence:
            entry["reason"] = suggestion.evidence[:120]

    payload["filled"] += added
    payload["from_resume"] = added
    log.info("api.resume_answers", asked=len(askable), added=added)
    return payload


def _in_stated_unit(label: str, value: str) -> str:
    """Rewrite a salary to the unit the field's own label asks for.

    Indian forms commonly ask for lakhs or crores per annum rather
    than rupees. The stored figure is in rupees, so a field labelled
    "Current CTC in LPA" receiving 4300000 states a salary a hundred
    thousand times the real one, and nothing on the form shows it.

    Word matching is done on split tokens rather than a regex: the
    word-boundary escape this needed kept being written into the file
    as a literal backspace byte, which matches nothing and fails
    silently. Tokens cannot be corrupted that way.

    Only units the label states explicitly are converted. An
    unlabelled box keeps the recorded figure, because guessing the
    unit is how a salary expectation ends up absurd.
    """
    import re as _re

    tokens = set(_re.split(r"[^a-z]+", label.lower()))
    digits = _re.sub(r"[^0-9.]", "", value)
    if not digits:
        return value
    try:
        amount = float(digits)
    except ValueError:
        return value

    def trimmed(number: float) -> str:
        return f"{number:.2f}".rstrip("0").rstrip(".")

    if tokens & {"lpa", "lakh", "lakhs", "lac", "lacs"}:
        return trimmed(amount / 100_000)
    if tokens & {"crore", "crores", "cr", "cpa"}:
        return trimmed(amount / 10_000_000)
    return value


def _match_option(options: list[str], value: str) -> str:
    """Return the offered option matching a recorded answer, or "".

    Matching is deliberately narrow: exact text, then a leading phrase,
    then a singular/plural difference. Accenture offers "Job Boards"
    where the profile records "Job Board", and refusing that pairing
    left a required question blank over one letter.

    Nothing looser than this. Picking the nearest-looking option is how
    a wrong answer reaches a real application, and a blank field the
    user is told about is the better failure.
    """
    import re

    def norm(text: str) -> str:
        return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()

    def singular(text: str) -> str:
        """Drop one trailing "s". Plain slicing, no regex escape.

        A word-boundary escape was tried here and kept being written
        into the file as a literal backspace byte - matching nothing
        and failing silently. Slicing cannot be corrupted that way,
        and stripping every "s" would collide "buses" with "business".
        """
        return text[:-1] if text.endswith("s") else text

    candidates = [part.strip() for part in value.split("|") if part.strip()]
    normalised = [(option, norm(option)) for option in options]

    for candidate in candidates:
        target = norm(candidate)
        if not target:
            continue
        for option, option_norm in normalised:
            if option_norm == target:
                return option
        for option, option_norm in normalised:
            if singular(option_norm) == singular(target):
                return option
        for option, option_norm in normalised:
            if option_norm.startswith(target + " "):
                return option
    return ""


def parse_request(body: bytes) -> list[dict[str, Any]]:
    """Read the extension's request body.

    Args:
        body: Raw request bytes.

    Returns:
        The field list, empty if the body is unusable.
    """
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        log.warning("api.bad_request", error=str(exc))
        return []
    fields = payload.get("fields")
    return [f for f in fields if isinstance(f, dict)] if isinstance(fields, list) else []


__all__ = ["NEVER_ANSWERED", "answer_fields", "parse_request"]
