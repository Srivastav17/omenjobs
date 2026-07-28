"""Generic application form filling.

Works on any form by reading each field's visible label, placeholder,
name, and aria-label, then matching that text against the profile. Sites
with their own hand-built forms - Okta, most large companies who host
postings themselves - have none of Greenhouse's stable ids, so an
id-based adapter fills almost nothing on them.

The matching is deliberately conservative. A field whose label does not
map to a fact the user has recorded is left blank and reported, because a
plausible-looking guess on a real application is worse than an empty box
the user notices and fills.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omen_jobs.core.logging import get_logger
from omen_jobs.sites.forms.base import FieldKind, FillPlan, FormField, PlannedEntry

if TYPE_CHECKING:  # pragma: no cover
    from playwright.async_api import Page

log = get_logger(__name__)

# Reads every identifying attribute, not just the label: hand-built forms
# frequently label by placeholder or aria-label alone.
DISCOVER_JS = """
() => {
  const out = [];
  // Controls that perform an action rather than hold a value. Filling or
  // clicking one is never something this tool should do - a submit button
  // is the one element that must stay untouched.
  const ACTIONS = ['submit', 'button', 'reset', 'image'];
  document.querySelectorAll('input, select, textarea').forEach(el => {
    if (el.type === 'hidden') return;
    if (ACTIONS.includes((el.type || '').toLowerCase())) return;
    // offsetParent is not a reliable visibility test: widgets like the
    // phone country picker keep a 0x0 search input that reports a parent
    // and then refuses every click. Measure the box instead.
    if (el.type !== 'file') {
      const r = el.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) return;
    }
    let label = '';
    if (el.id) {
      const l = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
      if (l) label = l.innerText;
    }
    if (!label && el.closest('label')) label = el.closest('label').innerText;
    if (!label) {
      // Only look at a label that is a direct sibling. Walking further up
      // picks the heading of whatever section the element happens to sit
      // in, which mislabels unrelated controls.
      const wrap = el.parentElement;
      const heading = wrap ? wrap.querySelector(':scope > label, :scope > legend') : null;
      if (heading) label = heading.innerText;
    }
    label = (label || '').replace(/\\s+/g, ' ').replace(/\\*\\s*$/, '').trim();
    out.push({
      tag: el.tagName.toLowerCase(),
      type: el.type || '',
      id: el.id || '',
      name: el.name || '',
      role: el.getAttribute('role') || '',
      placeholder: el.getAttribute('placeholder') || '',
      aria: el.getAttribute('aria-label') || '',
      required: !!(el.required || el.getAttribute('aria-required') === 'true'),
      label: label,
      options: el.tagName.toLowerCase() === 'select'
        ? [...el.options].map(o => o.text.trim()) : []
    });
  });
  return out;
}
"""

# Keys holding a value (a number, a name, a URL). A yes/no question that
# happens to mention one of these must not be answered with it: "Do you
# have 5+ years of experience?" is not asking for "18".
_VALUE_KEYS = frozenset({
    "years_experience", "notice_period", "expected_salary", "current_salary",
    "current_company", "current_title", "city", "state", "country", "location",
})

# A question can begin mid-label. NxtWave asks "This role is for
# Hyderabad location. Are you willing to relocate to Hyderabad?", where
# anchoring at the start missed the question entirely and the label was
# answered with a city instead of yes.
_QUESTION = re.compile(
    r"(^|[.?!]\s+)(do|does|are|is|have|has|will|would|can|did|were)\b",
    re.IGNORECASE,
)


# Ordered: the first pattern that matches wins, so the specific ones come
# before the general. "First name" must beat a bare "name", and "nature of
# disability" must beat "disability".
PATTERNS: tuple[tuple[str, str], ...] = (
    (r"first\s*name|given\s*name|^fname", "first_name"),
    (r"last\s*name|family\s*name|surname|^lname", "last_name"),
    (r"full\s*name|^name$|your name", "full_name"),
    (r"e-?mail", "email"),
    # "Your Number" is how a Google Form asks for a phone number.
    # Anchored so it cannot swallow "Employee Number" or "Number of
    # years", which are not contact details.
    (r"phone|mobile|contact number|^your number$|^number$", "phone"),
    (r"linked\s*in", "linkedin"),
    (r"git\s*hub", "github"),
    (r"\bwebsite\b|portfolio|personal site|blog", "portfolio"),
    (r"^city$|current city|city of residence", "city"),
    (r"^state$|state of residence|province", "state"),
    # "the status that allows you to work and live in that Country" asks
    # about immigration status, not location - it must never receive
    # "India". Answered from work_status when recorded, left alone when
    # not, since it is a legal declaration.
    (r"status that allows|immigration status|work status", "work_status"),
    # Anchored on being *located*, not merely on the word "country".
    # "the country where you're planning to work from" is an eligibility
    # question and belongs to legally_authorized further down.
    (
        r"^country$|country of residence"
        r"|country (in which|where) you are (located|based|living|residing)",
        "country",
    ),
    # Before location: "Are you willing to relocate to Hyderabad?" is a
    # yes/no question that contains a city, and matching location first
    # answered it with the city.
    (r"willing to relocate|open to relocat|relocate to", "willing_to_relocate"),
    (r"location|where are you based", "location"),
    (r"resume|^cv$|curriculum", "resume"),
    (r"cover\s*letter", "cover_letter"),
    (r"years?\s*(of)?\s*(relevant|total|work)?\s*experience", "years_experience"),
    # Before notice_period: a field asking for days wants a bare number,
    # and "30 days" fails its validation.
    (
        r"available to join.*\(?in days\)?|join.*in days|days to join"
        r"|notice period.*\(?in days\)?",
        "notice_period_days",
    ),
    (r"available to join|joining time|earliest.*(join|start)", "notice_period"),
    (r"notice\s*period", "notice_period"),
    # The country code sits in its own control next to the number, so the
    # full "+91 …" string never reaches it.
    (r"country code|dial code|isd", "phone_country_code"),
    # Before current_company: "a non-compete with your previous or current
    # employer" contains "current employer" and would otherwise be
    # answered with the employer's name.
    (r"non-?compete", "non_compete"),
    (r"current (company|employer|organisation|organization)", "current_company"),
    (r"current (title|role|designation|position)", "current_title"),
    # Words intervene in practice: "expected total annual compensation",
    # "desired base salary". Requiring adjacency missed all of them.
    (
        r"(expected|desired|requested)\b[\w\s]{0,24}?\b(ctc|salary|compensation|pay)",
        "expected_salary",
    ),
    (r"current\b[\w\s]{0,20}?\b(ctc|salary|compensation)", "current_salary"),
    # Screening
    (
        r"legally authori[sz]ed|authori[sz]ed to work|work authori"
        r"|legally eligible to work|eligible to work in",
        "legally_authorized",
    ),
    (r"sponsorship|require.*visa|visa.*require", "requires_sponsorship"),
    # Recorded facts, not inferences. The profile already said "Indian
    # citizen", but it said so under work authorisation, so the model was
    # right to refuse to read a nationality out of it. Storing them as
    # their own answers is the fix; guessing would not have been.
    (r"\bnationality\b|national origin", "nationality"),
    (r"\bcitizenship\b|citizen of which|country of citizenship", "citizenship"),
    (r"family member|personal relationship|relative.*employ|know anyone", "related_to_employee"),
    # Words intervene: Accenture asks "Have you previously *been*
    # employed by Accenture?", which adjacency missed, sending a question
    # already answered in the profile to the model instead.
    # "Have you ever worked for Broadridge as an employee..." names the
    # company rather than "us", and uses "ever worked" not "previously
    # employed", so the earlier pattern missed it and a question the
    # profile answers went to the model. "ever worked/employed" and
    # "worked/employed (for|at|with|by) <anything>" cover the common
    # phrasings without matching "worked on" a project.
    (
        r"previously[\w\s]{0,10}?(employed|worked)|former employee"
        r"|have you[\w\s]{0,14}?been employed"
        r"|ever (been )?(employed|worked)"
        r"|employed (for|at|with|by)\b|worked (for|at|by)\b",
        "previously_employed",
    ),
    (r"non-?compete", "non_compete"),
    (r"how did you hear|referral source|where did you find", "how_did_you_hear"),
    (r"hybrid (role|model|work)|work.*hybrid|from our .* office", "open_to_hybrid"),
    (r"work (from|in) (the |our )?office|fully onsite|on-?site role", "open_to_onsite"),
    (r"convicted|criminal (record|history|offen)", "criminal_record"),
    # Voluntary EEO. Specific first.
    (r"lgbtq|lesbian.*gay.*bisexual|transgender", "lgbtq"),
    (r"nature of disabilit", "disability_nature"),
    (r"disabilit", "disability"),
    (r"pronouns", "pronouns"),
    (r"i identify as|gender identity|^gender|what gender", "gender"),
    (r"veteran", "veteran_status"),
    (r"ethnicit|^race|racial", "ethnicity"),
    (r"self-?identification data|demographic data survey"
     r"|consent to .* (collecting|processing) my responses", "selfid_consent"),
    (r"acknowledge|i agree|i consent|consent to|privacy notice"
     r"|notice at collection|please confirm you consent"
     r"|i (hereby )?certify|i confirm|to the best of my knowledge"
     r"|i understand that", "acknowledgement"),
)


def match_key(*texts: str) -> str | None:
    """Map a field's identifying text to a profile key.

    Args:
        texts: Label, placeholder, aria-label, and name, in that order of
            preference.

    Returns:
        The profile key, or ``None`` when nothing matches confidently.
    """
    for text in texts:
        lowered = (text or "").lower().strip()
        if not lowered:
            continue
        for pattern, key in PATTERNS:
            if re.search(pattern, lowered):
                # A None key marks a question this tool recognises and
                # deliberately declines to answer, so it stops here rather
                # than falling through to a looser pattern below.
                return key
    return None


def _country_code(phone: str) -> str:
    """Split the dialling code out of a stored phone number.

    Forms increasingly put the code in its own picker beside the number,
    and Keka rejects the application without it. Only codes that are
    actually recognised are returned - an unknown number yields nothing
    rather than a guess, because a wrong dialling code is a phone number
    that does not reach the candidate.

    Alternatives cover the several ways pickers label the same entry.
    """
    known = {
        "+91": "+91|India (+91)|IN +91|India",
        "+1": "+1|United States (+1)|US +1",
        "+44": "+44|United Kingdom (+44)|UK +44",
    }
    stripped = phone.replace(" ", "").replace("-", "")
    for code in sorted(known, key=len, reverse=True):
        if stripped.startswith(code):
            return known[code]
    return ""


def profile_answers(profile: Any) -> dict[str, str]:
    """Flatten the profile into every answer the matcher can ask for."""
    personal = getattr(profile, "personal", None)
    if personal is None:
        return {}

    links = getattr(profile, "links", None)
    prefs = getattr(profile, "preferences", None)
    address = getattr(personal, "address", None)
    self_id = getattr(profile, "self_identification", None)
    screening = getattr(profile, "screening", None)

    full_name = str(getattr(personal, "full_name", "")).strip()
    parts = full_name.split()

    answers: dict[str, str] = {
        "full_name": full_name,
        "first_name": parts[0] if parts else "",
        "last_name": " ".join(parts[1:]) if len(parts) > 1 else "",
        "email": str(getattr(personal, "email", "")),
        "phone": str(getattr(personal, "phone", "")),
        # Split out of the number for forms that ask separately. The
        # alternatives cover the several ways a picker lists the same
        # entry; only the first is ever typed into a free-text box.
        "phone_country_code": _country_code(str(getattr(personal, "phone", ""))),
    }

    if address is not None:
        answers["state"] = str(getattr(address, "state", ""))
        city = str(getattr(address, "city", ""))
        country = str(getattr(address, "country", ""))
        answers["city"] = city
        answers["country"] = country
        answers["location"] = ", ".join(p for p in (city, country) if p)

    if links is not None:
        answers["linkedin"] = str(getattr(links, "linkedin", ""))
        answers["github"] = str(getattr(links, "github", ""))
        answers["portfolio"] = str(getattr(links, "portfolio", ""))

    if prefs is not None:
        years = getattr(prefs, "years_of_experience", 0)
        if years:
            answers["years_experience"] = f"{years:g}"
        notice = getattr(prefs, "notice_period_days", 0)
        if notice:
            answers["notice_period"] = f"{notice} days"
            # Keka asks "Available To Join (in days)" and validates the
            # box as a number, so "30 days" is rejected. The unit is in
            # the label; the field wants the bare figure.
            answers["notice_period_days"] = str(notice)
        currency = getattr(prefs, "currency", "")
        for key, attr in (("expected_salary", "expected_salary"), ("current_salary", "current_salary")):
            value = getattr(prefs, attr, None)
            if value:
                answers[key] = f"{value:,.0f} {currency}".strip()
        answers["willing_to_relocate"] = (
            "Yes" if getattr(prefs, "willing_to_relocate", False) else "No"
        )

    for source, keys in (
        (
            self_id,
            (
                "gender",
                "pronouns",
                "lgbtq",
                "disability",
                "veteran_status",
                "ethnicity",
                "selfid_consent",
            ),
        ),
        (
            screening,
            (
                "legally_authorized",
                "work_status",
                "nationality",
                "citizenship",
                "requires_sponsorship",
                "related_to_employee",
                "previously_employed",
                "non_compete",
                "acknowledgement",
                "open_to_hybrid",
                "open_to_onsite",
                "criminal_record",
                "how_did_you_hear",
                "current_company",
                "current_title",
            ),
        ),
    ):
        if source is not None:
            for key in keys:
                answers[key] = str(getattr(source, key, "") or "")

    return {k: v for k, v in answers.items() if v}


class GenericForm:
    """Fills any application form by matching field labels."""

    slug = "generic"

    async def discover(self, target: Any) -> list[FormField]:
        """Enumerate fillable fields on a page or frame."""
        raw: list[dict[str, Any]] = await target.evaluate(DISCOVER_JS)
        fields: list[FormField] = []
        for entry in raw:
            selector = _selector_for(entry)
            if selector is None:
                continue
            fields.append(
                FormField(
                    selector=selector,
                    label=_best_label(entry),
                    kind=_kind_for(entry),
                    required=bool(entry.get("required")),
                    options=[str(o) for o in entry.get("options") or []],
                )
            )
        return fields

    def plan(
        self,
        fields: list[FormField],
        *,
        profile: Any,
        resume_path: Path | None,
        captcha_present: bool = False,
    ) -> FillPlan:
        """Decide what to enter and what to leave for the user."""
        plan = FillPlan()
        if not fields:
            plan.blockers.append(
                "No application form was found on this page. It is probably a "
                "careers landing page rather than the posting itself."
            )
            return plan

        answers = profile_answers(profile)
        resume_attached = False
        seen_selectors: set[str] = set()

        for field in fields:
            # Hidden duplicates of the same input appear on forms that
            # render a mobile and a desktop variant; filling both is
            # harmless but reports doubled counts and confuses the review.
            if field.selector in seen_selectors:
                continue
            seen_selectors.add(field.selector)
            if "recaptcha" in field.selector.lower() or "captcha" in field.label.lower():
                continue

            # Second guard, in case a discovery change ever lets one
            # through: nothing that submits or resets a form is fillable.
            if re.search(r"submit|reset", f"{field.selector} {field.label}", re.I):
                continue

            key = match_key(field.label, field.selector, field.options and "" or "")

            if key == "resume":
                # Only a real file input gets a path. Forms often offer
                # "Upload / Paste" as alternatives, and typing a Windows
                # path into the paste textarea would put "C:\Users\..."
                # where the resume text belongs.
                usable = (
                    field.kind is FieldKind.FILE
                    and resume_path is not None
                    and resume_path.exists()
                    and not resume_attached
                )
                if usable:
                    plan.entries.append(
                        PlannedEntry(field, str(resume_path), source="tailored resume")
                    )
                    resume_attached = True
                else:
                    plan.unmapped.append(field)
                continue

            if key == "cover_letter":
                plan.unmapped.append(field)
                continue

            # A question wanting yes/no must not receive a stored value.
            if key in _VALUE_KEYS and _QUESTION.search(field.label or ""):
                plan.unmapped.append(field)
                continue

            value = answers.get(key or "")
            if not value:
                plan.unmapped.append(field)
                continue

            # For a fixed set of choices, only fill when the recorded
            # answer actually appears among them. Forcing "Yes" into a
            # dropdown offering "I am authorized" would silently fail or,
            # worse, select something else.
            if field.options:
                chosen = _closest_option(field.options, value)
                if chosen is None:
                    plan.unmapped.append(field)
                    continue
                value = chosen

            plan.entries.append(PlannedEntry(field, value))

        if captcha_present:
            plan.blockers.append(
                "This form has a CAPTCHA. This tool does not solve them, so you "
                "complete the check and submit in the open browser."
            )

        log.info(
            "form.planned",
            site=self.slug,
            fill=len(plan.entries),
            unmapped=len(plan.unmapped),
            required_unmapped=len(plan.required_unmapped),
        )
        return plan

    async def apply_plan(self, target: Any, plan: FillPlan) -> list[str]:
        """Enter the planned values."""
        failures: list[str] = []
        for entry in plan.entries:
            try:
                locator = target.locator(entry.field.selector).first
                kind = entry.field.kind
                if kind is FieldKind.FILE:
                    await locator.set_input_files(entry.value)
                    await target.wait_for_timeout(900)
                elif kind is FieldKind.SELECT:
                    await locator.select_option(label=entry.value)
                elif kind is FieldKind.COMBOBOX:
                    await fill_combobox(target, locator, entry.value)
                elif kind is FieldKind.CHECKBOX:
                    if entry.value.lower() in {"yes", "true", "1", "i acknowledge"}:
                        await locator.check()
                else:
                    await locator.fill(entry.value)
            except Exception as exc:
                failures.append(
                    f"{entry.field.label or entry.field.selector}: {type(exc).__name__}"
                )
                log.warning(
                    "form.fill_failed", selector=entry.field.selector, error=str(exc)
                )
        return failures


async def fill_combobox(target: Any, locator: Any, value: str) -> None:
    """Fill a react-select style combobox by picking a listed option.

    ``fill()`` sets the DOM value without the keystrokes the component
    listens for, so the widget keeps its own state, still shows
    "Select...", and submits empty. Nine of Degreed's required fields
    failed exactly this way.

    Pressing Enter is not safe either - on a substring-filtered list it
    takes the first entry, which is how typing "India" once selected
    "British Indian Ocean Territory". The options are read and matched.

    Args:
        target: The page or frame.
        locator: The combobox input.
        value: The answer to select.

    Raises:
        ValueError: If no option matches confidently, so the caller
            reports the field as one the user must complete.
    """
    await locator.click()
    await target.wait_for_timeout(350)
    # Typing filters the list. Only the first alternative is typed - the
    # others are matched against whatever the filter leaves, and a broad
    # fallback like "Other" would filter everything else away.
    await locator.type(_candidates(value)[0] if _candidates(value) else value, delay=35)
    await target.wait_for_timeout(700)

    # Scope the options to THIS control's own listbox. A page-wide
    # [role=option] query picks up whatever other widget has a listbox in
    # the DOM - on Degreed the phone number field keeps a 246-entry
    # country list mounted, so every dropdown appeared to be offering
    # "Afghanistan, Albania, Algeria" and nothing ever matched.
    listbox_id = await locator.get_attribute("aria-controls")
    # An attribute selector rather than "#id": react-select generates ids
    # containing characters that are invalid in a CSS id selector, and the
    # click then fails with a SyntaxError instead of finding the option.
    scope = f'[id="{listbox_id}"]' if listbox_id else None

    if scope:
        option_locator = target.locator(f"{scope} [role=option]")
    else:
        option_locator = locator.locator(
            "xpath=ancestor::*[contains(@class,'select')][1]"
        ).locator("[role=option]")

    try:
        await option_locator.first.wait_for(state="visible", timeout=6000)
    except Exception:
        # Some widgets only render the menu on a second interaction, and
        # a page filling many dropdowns in sequence can still be settling.
        await locator.click()
        await target.wait_for_timeout(900)
        try:
            await option_locator.first.wait_for(state="visible", timeout=4000)
        except Exception as exc:
            raise ValueError("the option list did not open") from exc

    options = [text.strip() for text in await option_locator.all_inner_texts()]
    if not options:
        raise ValueError("no options appeared")

    match = _closest_option(options, value)
    if match is None:
        raise ValueError(
            f"no option matching {value!r} among {len(options)}: {options[:6]}"
        )

    await option_locator.filter(has_text=match).first.click()
    await target.wait_for_timeout(250)


def _selector_for(entry: dict[str, Any]) -> str | None:
    """Build a stable selector, preferring id then name.

    Always an attribute selector, never "#id". Greenhouse gives its
    demographic questions purely numeric ids like ``4017901003``, and
    ``#4017901003`` is invalid CSS - the click fails with a SyntaxError
    and the field is silently left empty. ``[id="..."]`` is valid for any
    id a form can produce.
    """
    element_id = str(entry.get("id") or "").strip()
    if element_id:
        return f'[id="{_attr_escape(element_id)}"]'
    name = str(entry.get("name") or "").strip()
    if name:
        tag = str(entry.get("tag") or "input")
        return f'{tag}[name="{_attr_escape(name)}"]'
    return None


def _attr_escape(value: str) -> str:
    """Escape quotes and backslashes for use inside an attribute selector."""
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _best_label(entry: dict[str, Any]) -> str:
    """Return the most human-readable identifier for a field."""
    for key in ("label", "aria", "placeholder", "name"):
        value = str(entry.get(key) or "").strip()
        if value:
            return value
    return str(entry.get("id") or "")


def _kind_for(entry: dict[str, Any]) -> FieldKind:
    """Classify a discovered element."""
    tag = str(entry.get("tag") or "")
    input_type = str(entry.get("type") or "").lower()

    if str(entry.get("role") or "").lower() == "combobox":
        return FieldKind.COMBOBOX
    if tag == "select":
        return FieldKind.SELECT
    if tag == "textarea":
        return FieldKind.TEXTAREA
    return {
        "file": FieldKind.FILE,
        "email": FieldKind.EMAIL,
        "tel": FieldKind.PHONE,
        "checkbox": FieldKind.CHECKBOX,
        "radio": FieldKind.CHECKBOX,
        "text": FieldKind.TEXT,
        "url": FieldKind.TEXT,
        "number": FieldKind.TEXT,
    }.get(input_type, FieldKind.UNKNOWN)


def _candidates(value: str) -> list[str]:
    """Split a recorded answer into acceptable alternatives, best first.

    Forms word the same choice differently - "Company Website" here,
    "Company site" there, only "Other" somewhere else. Writing the profile
    value as ``Company Website|LinkedIn|Other`` lets one recorded answer
    satisfy all of them, instead of the field silently staying empty
    because the exact wording was absent.

    Args:
        value: A recorded answer, optionally pipe-separated.

    Returns:
        The alternatives in preference order.
    """
    return [part.strip() for part in value.split("|") if part.strip()]


def _closest_option(options: list[str], value: str) -> str | None:
    """Find the option a recorded answer corresponds to.

    Exact match first, then a prefix match so "Yes" finds "Yes, I am
    authorized". Anything looser is refused - picking the nearest-looking
    option on a legal attestation is not a guess worth making.
    """
    def norm(text: str) -> str:
        return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()

    # Each alternative is tried in turn, exact match before prefix, so a
    # form offering only "Other" still gets answered when the profile
    # lists it as a fallback.
    for candidate in _candidates(value):
        target = norm(candidate)
        if not target:
            continue
        for option in options:
            if norm(option) == target:
                return option
        for option in options:
            if norm(option).startswith(target + " "):
                return option
    return None


__all__ = ["DISCOVER_JS", "PATTERNS", "GenericForm", "match_key", "profile_answers"]
