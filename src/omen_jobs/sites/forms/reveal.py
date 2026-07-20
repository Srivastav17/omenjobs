"""Revealing an application form that starts hidden.

Most employers who host their own careers pages show the job description
first and only render the form after an "Apply" click. Discovery run
against the landing page finds nothing and reports a page with no form,
when the form is one click away.

This clicks that button. It is deliberately narrow about what counts as
one: a control whose visible text is an apply verb, never something that
merely contains the word. "Apply" and "Apply now" qualify; "How to apply"
and "Applied filters" do not, and neither does anything that looks like a
submit control - clicking the wrong thing on an application page is the
mistake worth avoiding here.
"""

from __future__ import annotations

import re
from typing import Any

from omen_jobs.core.logging import get_logger

log = get_logger(__name__)

# Matched against a control's whole visible text, anchored at both ends,
# so "How to apply" and "Applied filters" cannot match.
_APPLY_TEXT = re.compile(
    r"^\s*(apply|apply now|apply for this job|apply to this job"
    r"|apply online|start (your )?application|begin application"
    r"|i'?m interested|submit (your )?(cv|resume))\s*$",
    re.IGNORECASE,
)

# Never clicked, whatever their text says.
_FORBIDDEN = re.compile(r"submit application|send application|finish|confirm", re.I)

# Where a form is considered present once the click lands.
_FORM_PRESENT = (
    "input[type=file]",
    "input[name*=first]",
    "input[id*=first]",
    "input[type=email]",
    "input[autocomplete=given-name]",
)


async def has_form(target: Any) -> bool:
    """Whether the page or frame shows an *application* form.

    A sign-in page has an email field too, and counting it means the
    filler cheerfully types a candidate's details into a login box and
    reports success. Employers who require a candidate account -
    Accenture, Deloitte, Workday and iCIMS sites - all land there after
    the apply click, so this distinction is the common case, not an edge
    case.
    """
    if await _looks_like_login(target):
        return False

    for selector in _FORM_PRESENT:
        try:
            if await target.locator(selector).count():
                return True
        except Exception:
            continue
    return False


_LOGIN_TEXT = re.compile(
    r"sign in|log in|create (an )?account|register|returning (user|candidate)"
    r"|forgot (your )?password",
    re.I,
)


async def _looks_like_login(target: Any) -> bool:
    """Whether this is a sign-in or registration page rather than a form.

    Requires both a password field and sign-in wording: a job form can
    mention "register for updates", and a password field alone appears in
    account-creation steps that are genuinely part of applying.
    """
    try:
        has_password = bool(await target.locator("input[type=password]").count())
        text = (await target.inner_text("body"))[:1500]
    except Exception:
        return False
    return has_password and bool(_LOGIN_TEXT.search(text))


async def reveal(page: Any, *, max_clicks: int = 2, settle_ms: int = 3000) -> bool:
    """Click through to the application form.

    Args:
        page: The page at the posting URL.
        max_clicks: How many apply-style controls to try. More than a
            couple means the guess is wrong and clicking on is reckless.
        settle_ms: How long to wait after each click.

    Returns:
        ``True`` if a form is visible when this returns.
    """
    if await has_form(page):
        return True

    candidates = await _find_apply_controls(page)
    if not candidates:
        log.info("reveal.no_apply_control")
        return False

    for index, description in enumerate(candidates[:max_clicks]):
        try:
            locator = page.locator(description["selector"]).nth(description["index"])
            await locator.scroll_into_view_if_needed(timeout=4000)
            await locator.click(timeout=6000)
            await page.wait_for_timeout(settle_ms)

            # The click may open a new tab rather than navigate.
            pages = page.context.pages
            target = pages[-1] if len(pages) > 1 else page
            if target is not page:
                await target.wait_for_timeout(settle_ms)

            if await has_form(target):
                log.info(
                    "reveal.form_shown",
                    via=description["text"][:40],
                    new_tab=target is not page,
                )
                return True
        except Exception as exc:
            log.debug(
                "reveal.click_failed", text=description["text"][:30], error=str(exc)
            )

    log.info("reveal.no_form_after_clicks", tried=min(len(candidates), max_clicks))
    return False


async def _find_apply_controls(page: Any) -> list[dict[str, Any]]:
    """Locate controls whose visible text is an apply verb."""
    try:
        found = await page.evaluate(
            """
            () => {
              const out = [];
              const nodes = [...document.querySelectorAll('a, button, [role=button]')];
              nodes.forEach((el, i) => {
                const text = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
                if (!text || text.length > 40) return;
                const r = el.getBoundingClientRect();
                if (r.width === 0 || r.height === 0) return;
                out.push({ text: text, tag: el.tagName.toLowerCase(), index: i });
              });
              return out;
            }
            """
        )
    except Exception as exc:
        log.warning("reveal.scan_failed", error=str(exc))
        return []

    candidates: list[dict[str, Any]] = []
    seen_text: set[str] = set()
    for entry in found:
        text = str(entry.get("text", ""))
        if not _APPLY_TEXT.match(text) or _FORBIDDEN.search(text):
            continue
        key = text.lower()
        if key in seen_text:
            continue
        seen_text.add(key)
        candidates.append(
            {
                "text": text,
                # Located by text rather than the scan index, which shifts
                # as soon as anything on the page re-renders.
                "selector": f"a:has-text('{text}'), button:has-text('{text}')",
                "index": 0,
            }
        )

    log.info("reveal.candidates", found=[c["text"] for c in candidates][:4])
    return candidates


__all__ = ["has_form", "reveal"]
