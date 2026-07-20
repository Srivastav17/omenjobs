"""Greenhouse application forms.

Greenhouse gives its core fields stable ids - ``first_name``, ``email``,
``resume`` - which makes them safe to target directly. Everything beyond
that is a per-company custom question with a generated id, matched by its
visible label or left alone.

Greenhouse forms carry a reCAPTCHA. This project does not solve CAPTCHAs,
so its presence is recorded as a blocker: the fields get filled, the
browser stays open, and the user completes the check and submits. That is
a deliberate stopping point, not a missing feature.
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

# JavaScript run in the page to enumerate the form. Kept as one string so
# the escaping stays in one place rather than spread across f-strings.
_DISCOVER_JS = """
() => {
  const out = [];
  document.querySelectorAll('input, select, textarea').forEach(el => {
    if (el.type === 'hidden') return;
    if (el.offsetParent === null && el.type !== 'file') return;
    let label = '';
    if (el.id) {
      const l = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
      if (l) label = l.innerText;
    }
    if (!label && el.closest('label')) label = el.closest('label').innerText;
    label = (label || '').replace(/\\s+/g, ' ').replace(/\\*$/, '').trim();
    out.push({
      tag: el.tagName.toLowerCase(),
      type: el.type || '',
      id: el.id || '',
      role: el.getAttribute('role') || '',
      required: !!(el.required || el.getAttribute('aria-required') === 'true'
                   || /\\*\\s*$/.test(label)),
      label: label,
      options: el.tagName.toLowerCase() === 'select'
        ? [...el.options].map(o => o.text.trim()) : []
    });
  });
  return out;
}
"""

_CAPTCHA_JS = """
() => !!(document.querySelector('[id^="g-recaptcha"], .g-recaptcha, iframe[src*="recaptcha"]')
        || document.querySelector('iframe[src*="hcaptcha"], .h-captcha'))
"""

# Core fields, matched on Greenhouse's stable ids.
_CORE_IDS = {
    "first_name": ("first_name", FieldKind.TEXT),
    "last_name": ("last_name", FieldKind.TEXT),
    "email": ("email", FieldKind.EMAIL),
    "phone": ("phone", FieldKind.PHONE),
    "resume": ("resume", FieldKind.FILE),
    "cover_letter": ("cover_letter", FieldKind.FILE),
}

# Custom questions matched on their label. Only patterns with an
# unambiguous answer from the profile are here; anything else is left for
# the user, because guessing on their behalf is the failure mode that
# matters.
_LABEL_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"linkedin", "linkedin"),
    (r"\bwebsite\b|portfolio|personal site", "portfolio"),
    (r"github", "github"),
    (r"\bcountry\b", "country"),
    (r"current (company|employer)", "current_company"),
    (r"notice period", "notice_period"),
    (r"years? of (relevant )?experience", "years_experience"),
    # Voluntary EEO questions. Answered only from what the user recorded
    # in their profile - never inferred. "I identify as" must be matched
    # before the broader gender pattern or it falls through.
    (r"lgbtq|lesbian.*gay.*bisexual|transgender", "lgbtq"),
    (r"nature of disabilit", "disability_nature"),
    (r"disabilit", "disability"),
    (r"i identify as|^gender$|gender identity", "gender"),
    (r"veteran", "veteran_status"),
    (r"ethnicit|race", "ethnicity"),
)


class GreenhouseForm:
    """Discovers and fills a Greenhouse application form."""

    slug = "greenhouse"

    async def discover(self, page: Page) -> list[FormField]:
        """Enumerate the visible fields on the form.

        Args:
            page: A page already at the posting URL.

        Returns:
            Every field found, in document order.
        """
        raw: list[dict[str, Any]] = await page.evaluate(_DISCOVER_JS)
        fields: list[FormField] = []
        for entry in raw:
            element_id = str(entry.get("id") or "")
            if not element_id:
                # Without an id there is no stable way to target the field
                # across renders, so it is not something to fill blind.
                continue
            fields.append(
                FormField(
                    selector=f"#{element_id}",
                    label=str(entry.get("label") or "").strip(),
                    kind=_kind_for(entry),
                    required=bool(entry.get("required")),
                    options=[str(o) for o in entry.get("options") or []],
                )
            )
        return fields

    @staticmethod
    def form_frame(page: Page) -> Any:
        """Return the frame that actually holds the application form.

        Companies who host the posting on their own careers site embed
        Greenhouse in an iframe. Querying only the main frame finds
        nothing and reports a page with no form, when the form is right
        there one frame down.

        Args:
            page: The page at the posting URL.

        Returns:
            The Greenhouse embed frame, or the page itself when the form
            is hosted directly.
        """
        for frame in page.frames:
            url = (frame.url or "").lower()
            if "greenhouse.io" in url and ("embed" in url or "job_app" in url):
                log.info("form.frame_found", url=frame.url[:80])
                return frame
        return page

    async def reveal_form(self, page: Page) -> bool:
        """Click through to the form when the landing page hides it.

        Companies that host the posting on their own site show the job
        description with an "Apply" button, and only render the form after
        it is clicked. Without this the discovery step finds nothing and
        reports a page with no form, when the form is one click away.

        Args:
            page: A page at the posting URL.

        Returns:
            ``True`` if a form became visible.
        """
        if await self._has_form(page):
            return True

        for selector in (
            "a:has-text('Apply')",
            "button:has-text('Apply')",
            "[class*=apply] a",
            "[id*=apply] a",
        ):
            try:
                candidate = page.locator(selector).first
                if not await candidate.count():
                    continue
                await candidate.click(timeout=5000)
                # The click either navigates or expands a section; both
                # need a moment before the fields exist.
                await page.wait_for_timeout(2500)
                if await self._has_form(page):
                    log.info("form.revealed", site=self.slug, via=selector)
                    return True
            except Exception as exc:
                log.debug("form.reveal_failed", selector=selector, error=str(exc))

        return False

    @staticmethod
    async def _has_form(page: Page) -> bool:
        """Whether the page currently shows recognisable form fields."""
        try:
            return bool(
                await page.evaluate(
                    "() => !!document.querySelector("
                    "'#first_name, #email, input[name=first_name], "
                    "input[autocomplete=given-name]')"
                )
            )
        except Exception:
            return False

    async def has_captcha(self, page: Page) -> bool:
        """Whether the page presents a CAPTCHA."""
        try:
            return bool(await page.evaluate(_CAPTCHA_JS))
        except Exception:
            # A page that cannot be inspected is assumed to be guarded.
            # Wrongly claiming a CAPTCHA costs one manual submission;
            # wrongly claiming none could mean a silent failed submit.
            return True

    def plan(
        self,
        fields: list[FormField],
        *,
        profile: Any,
        resume_path: Path | None,
        captcha_present: bool,
    ) -> FillPlan:
        """Decide what to enter, and what to leave alone.

        Args:
            fields: Fields discovered on the form.
            profile: The user profile supplying values.
            resume_path: The tailored resume to attach.
            captcha_present: Whether a CAPTCHA was detected.

        Returns:
            A :class:`FillPlan`.
        """
        plan = FillPlan()
        answers = _profile_answers(profile)

        # No fields at all means this is not an application form. Several
        # companies point their board URL at a marketing careers page, and
        # reporting "filled 0 of 0" as success would tell the user the
        # form is ready when nothing was even found.
        if not fields:
            plan.blockers.append(
                "No application form was found on this page. It is probably a "
                "careers landing page rather than the posting itself - open the "
                "URL and find the real 'Apply' link."
            )
            return plan

        for field in fields:
            element_id = field.selector.lstrip("#")

            if element_id.startswith("g-recaptcha"):
                continue

            key = _CORE_IDS.get(element_id, (None, None))[0]
            if key is None:
                key = _match_label(field.label)

            if key == "resume":
                if resume_path is not None and resume_path.exists():
                    plan.entries.append(
                        PlannedEntry(field, str(resume_path), source="tailored resume")
                    )
                else:
                    plan.unmapped.append(field)
                continue

            if key == "cover_letter":
                # Cover letters are not generated yet, and attaching the
                # resume here would be worse than leaving it empty.
                plan.unmapped.append(field)
                continue

            value = answers.get(key or "")
            if value:
                plan.entries.append(PlannedEntry(field, value))
            else:
                plan.unmapped.append(field)

        if captcha_present:
            plan.blockers.append(
                "This form has a reCAPTCHA. This tool does not solve CAPTCHAs, "
                "so you finish the check and submit in the open browser."
            )

        log.info(
            "form.planned",
            site=self.slug,
            fill=len(plan.entries),
            unmapped=len(plan.unmapped),
            required_unmapped=len(plan.required_unmapped),
            blockers=len(plan.blockers),
        )
        return plan

    async def apply_plan(self, page: Page, plan: FillPlan) -> list[str]:
        """Enter the planned values into the form.

        A field that will not accept its value is reported and skipped
        rather than retried differently - a second guess at a field is
        how wrong data reaches an employer.

        Args:
            page: The page holding the form.
            plan: What to enter.

        Returns:
            Human-readable failures, empty when everything was entered.
        """
        failures: list[str] = []

        for entry in plan.entries:
            try:
                locator = page.locator(entry.field.selector).first
                if entry.field.kind is FieldKind.FILE:
                    await locator.set_input_files(entry.value)
                    # Greenhouse swaps the input for an "attached" widget,
                    # so the element vanishes on success. Confirm by
                    # looking for the filename on the page instead.
                    await page.wait_for_timeout(1200)
                    filename = Path(entry.value).name
                    if filename not in await page.inner_text("body"):
                        failures.append(
                            f"{entry.field.label or 'resume'}: upload did not register"
                        )
                elif entry.field.kind is FieldKind.COMBOBOX:
                    await _fill_combobox(page, locator, entry.value)
                elif entry.field.kind is FieldKind.SELECT:
                    await locator.select_option(label=entry.value)
                else:
                    await locator.fill(entry.value)
                log.debug("form.filled", selector=entry.field.selector)
            except Exception as exc:
                failures.append(
                    f"{entry.field.label or entry.field.selector}: {type(exc).__name__}"
                )
                log.warning(
                    "form.fill_failed",
                    selector=entry.field.selector,
                    error=str(exc),
                )

        return failures


async def _fill_combobox(page: Page, locator: Any, value: str) -> None:
    """Fill a react-select style combobox by picking a matching option.

    ``fill()`` sets the DOM value without the keystrokes the component
    listens for, so the widget keeps its own state and submits empty
    while looking filled.

    Pressing Enter is not safe either. On the live Zenoti form, typing
    "India" and pressing Enter selected "British Indian Ocean Territory
    +246" - the first entry in a substring-filtered list - which would
    have sent the application with the wrong country and dialling code.
    So the option list is read and matched explicitly, and an ambiguous
    match is left for the user rather than guessed at.

    Args:
        page: The page holding the control.
        locator: The combobox input.
        value: The text to select.

    Raises:
        ValueError: If no option matches confidently. The caller reports
            this as a field the user must complete.
    """
    await locator.click()
    await locator.type(value, delay=45)
    await page.wait_for_timeout(800)

    options: list[str] = await page.evaluate(
        "() => [...document.querySelectorAll('[role=option]')].map(o => o.innerText.trim())"
    )
    if not options:
        raise ValueError("no options appeared")

    target = _canonical_option(value)
    match = next((o for o in options if _canonical_option(o) == target), None)
    if match is None:
        raise ValueError(f"no exact match for {value!r} among {len(options)} options")

    await page.locator("[role=option]", has_text=match).first.click()
    await page.wait_for_timeout(300)


def _canonical_option(text: str) -> str:
    """Reduce an option label to its comparable name.

    Country options arrive as "India +91"; the dialling code is display
    detail, not part of the name.
    """
    stripped = re.sub(r"\s*\+\d+\s*$", "", text.strip())
    return re.sub(r"[^a-z]+", " ", stripped.lower()).strip()


def _kind_for(entry: dict[str, Any]) -> FieldKind:
    """Classify a discovered element."""
    tag = str(entry.get("tag") or "")
    input_type = str(entry.get("type") or "").lower()

    if str(entry.get("role") or "").lower() == "combobox":
        # A text input that is really a widget. Treating it as plain text
        # sets the DOM value without committing it, so the field submits
        # empty while looking filled.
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
        "text": FieldKind.TEXT,
    }.get(input_type, FieldKind.UNKNOWN)


def _match_label(label: str) -> str | None:
    """Map a custom question's label to a profile key, or ``None``."""
    lowered = label.lower().strip()
    if not lowered:
        return None
    for pattern, key in _LABEL_PATTERNS:
        if re.search(pattern, lowered):
            return key
    return None


def _profile_answers(profile: Any) -> dict[str, str]:
    """Build the value for every key the matcher can produce."""
    personal = getattr(profile, "personal", None)
    links = getattr(profile, "links", None)
    prefs = getattr(profile, "preferences", None)
    if personal is None:
        return {}

    full_name = str(getattr(personal, "full_name", "")).strip()
    parts = full_name.split()
    first = parts[0] if parts else ""
    last = " ".join(parts[1:]) if len(parts) > 1 else ""

    address = getattr(personal, "address", None)
    answers = {
        "first_name": first,
        "last_name": last,
        "email": str(getattr(personal, "email", "")),
        "phone": str(getattr(personal, "phone", "")),
        "country": str(getattr(address, "country", "")) if address else "",
        "linkedin": str(getattr(links, "linkedin", "")) if links else "",
        "github": str(getattr(links, "github", "")) if links else "",
        "portfolio": str(getattr(links, "portfolio", "")) if links else "",
    }

    if prefs is not None:
        years = getattr(prefs, "years_of_experience", 0)
        if years:
            answers["years_experience"] = f"{years:g}"
        notice = getattr(prefs, "notice_period_days", 0)
        if notice:
            answers["notice_period"] = f"{notice} days"

    # Voluntary EEO answers, only ever what the user recorded themselves.
    # A blank stays blank: these are optional by law and none of them can
    # be inferred from anything else in the profile.
    self_id = getattr(profile, "self_identification", None)
    if self_id is not None:
        for key in ("gender", "lgbtq", "disability", "veteran_status", "ethnicity"):
            answers[key] = str(getattr(self_id, key, "") or "")

    return {k: v for k, v in answers.items() if v}


__all__ = ["GreenhouseForm"]
