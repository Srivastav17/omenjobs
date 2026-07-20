"""Assisted application.

Opens a posting in a real browser with everything the form needs already
prepared, and records the attempt. It does not fill fields and it does
not click submit.

That boundary is deliberate. Submitting is irreversible and happens under
the user's name: a mis-filled field or a wrong resume reaches a real
employer and cannot be recalled. Automated submission also conflicts with
several of these sites' terms. So the automation stops at the last safe
point - everything staged, the browser open, the decision the user's.

The application is recorded before the browser opens, so an interrupted
run leaves a trace rather than a silent gap in the history.
"""

from __future__ import annotations

import inspect

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from omen_jobs.core.clock import utcnow
from omen_jobs.core.exceptions import (
    InterventionReason,
    OmenError,
    InterventionRequired,
    SiteError,
)
from omen_jobs.core.logging import get_logger
from omen_jobs.models.application import Application, ApplicationStatus, SubmitMode
from omen_jobs.models.job import Job, JobStatus
from omen_jobs.sites.forms import FORM_ADAPTERS
from omen_jobs.sites.forms import reveal
from omen_jobs.sites.forms.generic import GenericForm
from omen_jobs.sites.forms.base import FieldKind, FillPlan, PlannedEntry
from omen_jobs.storage.unit_of_work import UnitOfWork

log = get_logger(__name__)


@dataclass(slots=True)
class FillOutcome:
    """What a form-filling run achieved.

    Args:
        plan: What was intended, including what could not be mapped.
        failures: Fields that refused their value.
        screenshot: The filled form, captured before handing over.
        final_url: Where the browser ended up, which is the only hint
            available about whether a submission went through.
    """

    plan: FillPlan
    failures: list[str] = field(default_factory=list)
    screenshot: Path | None = None
    final_url: str = ""
    suggestions: list[Any] = field(default_factory=list)
    confirmation: Any = None

    @property
    def looks_submitted(self) -> bool:
        """Whether the landing URL suggests a completed submission.

        A hint for the confirmation prompt, never a substitute for it.
        Greenhouse redirects on success, but inferring submission from a
        URL and recording it as fact would corrupt the history whenever
        the guess is wrong.
        """
        lowered = self.final_url.lower()
        return any(token in lowered for token in ("thank", "confirmation", "submitted"))


@dataclass(slots=True)
class ApplicationPacket:
    """Everything needed to fill one application by hand.

    Args:
        job: The posting being applied to.
        resume_path: The tailored resume to attach.
        answers: Reusable form answers from the profile.
        warnings: Review findings the user should see before sending.
        application: The recorded application row.
    """

    job: Job
    resume_path: Path | None
    answers: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    application: Application | None = None


class ApplyService:
    """Stages applications and records them.

    Args:
        uow: Unit of work owning the application repository.
        tracker: Supplies the daily quota check.
        profile: The user profile, for reusable answers.
        settings: Application settings, for the per-site submit mode.
    """

    def __init__(
        self, uow: UnitOfWork, tracker: Any, profile: Any, settings: Any,
        answerer: Any = None,
    ) -> None:
        self._uow = uow
        self._tracker = tracker
        self._profile = profile
        self._settings = settings
        self._answerer = answerer
        self._current_job: Any = None

    def prepare(self, job: Job) -> ApplicationPacket:
        """Stage an application without opening anything.

        Args:
            job: The posting to apply to.

        Returns:
            An :class:`ApplicationPacket`.

        Raises:
            InterventionRequired: If the daily quota is exhausted, or the
                job has already been applied to. Both are conditions the
                user should resolve rather than have overridden silently.
        """
        if not self._tracker.can_submit_today():
            raise InterventionRequired(
                f"Today's application limit of {self._settings.application.max_per_day} "
                "is used up. This cap exists to keep applications considered "
                "rather than sprayed.",
                reason=InterventionReason.DAILY_LIMIT_REACHED,
                job_id=job.id,
            )

        existing = self._uow.applications.get_for_job(job.id) if job.id else None
        if existing is not None and existing.status is ApplicationStatus.SUBMITTED:
            raise InterventionRequired(
                f"You have already applied to {job.company} for this role. "
                "Applying twice reads as carelessness.",
                reason=InterventionReason.VALIDATION_ERROR,
                job_id=job.id,
            )

        resume_path = self._latest_resume(job)
        warnings: list[str] = []
        if resume_path is None:
            warnings.append(
                "No tailored resume for this job. Run: omen tailor --job "
                f"{job.id}"
            )
        elif not resume_path.exists():
            warnings.append(f"The recorded resume is missing from disk: {resume_path}")

        application = existing or self._uow.applications.create(
            Application(
                job_id=job.id,
                status=ApplicationStatus.DRAFT,
                submit_mode=self._settings.submit_mode_for(job.site),
            )
        )

        return ApplicationPacket(
            job=job,
            resume_path=resume_path,
            answers=self._answers(),
            warnings=warnings,
            application=application,
        )

    def mark_submitted(self, packet: ApplicationPacket) -> Application:
        """Record that the user submitted this application.

        Called only after the user confirms they clicked submit. The tool
        never infers submission from a page state, because a wrong guess
        here corrupts the quota and the history in both directions.

        Args:
            packet: The staged packet.

        Returns:
            The updated application.
        """
        application = packet.application
        assert application is not None
        application.status = ApplicationStatus.SUBMITTED
        # The quota query counts rows with a submitted_at date. Leaving it
        # null marks the application submitted everywhere the user can see
        # while the daily cap silently never counts it - so the limit
        # would never trip no matter how many were sent.
        application.submitted_at = utcnow()
        updated = self._uow.applications.update(application)

        if packet.job.id is not None:
            self._uow.jobs.update_status(packet.job.id, JobStatus.APPLIED)

        log.info(
            "apply.submitted",
            job_id=packet.job.id,
            company=packet.job.company,
            application_id=updated.id,
        )
        return updated

    def mark_abandoned(self, packet: ApplicationPacket) -> Application:
        """Record that the user did not submit after all.

        Leaving the row as a draft is what makes a later run offer this
        job again rather than treating it as done.

        Args:
            packet: The staged packet.

        Returns:
            The unchanged application.
        """
        assert packet.application is not None
        log.info("apply.abandoned", job_id=packet.job.id, company=packet.job.company)
        return packet.application

    async def preflight(self, packet: ApplicationPacket, *, driver: Any) -> list[Any]:
        """Inspect the form without filling it, and report what is unknown.

        Runs headless and touches nothing. The point is to find the
        questions that neither the rules nor the resume can answer BEFORE
        a browser opens, so they can be answered once and recorded rather
        than discovered halfway through an application.

        Args:
            packet: The staged application.
            driver: An unstarted browser driver.

        Returns:
            The :class:`OpenQuestion` list, empty when nothing is unknown.
        """
        from omen_jobs.questions import from_fill

        adapter_class = FORM_ADAPTERS.get(packet.job.site) or GenericForm
        adapter = adapter_class()
        fallback = GenericForm()

        await driver.start(headless=True)
        try:
            context = await driver.new_context()
            page = await context.new_page()
            await driver.goto(page, packet.job.url)
            await page.wait_for_timeout(3000)

            target = (
                adapter.form_frame(page) if hasattr(adapter, "form_frame") else page
            )
            if hasattr(adapter, "reveal_form"):
                await adapter.reveal_form(target)

            # A sign-in wall presents a form - usually two fields - and
            # would otherwise be reported as a clean, fillable page. That
            # is a false "safe to open", which is worse than a warning.
            page_text = ""
            try:
                page_text = (await page.inner_text("body"))[:1200].lower()
            except Exception:
                pass
            gated = any(
                marker in page_text
                for marker in ("sign in to", "join now", "sign up to", "log in to continue")
            )

            fields = await adapter.discover(target)
            if gated and len(fields) <= 4:
                raise InterventionRequired(
                    "This page shows a sign-in wall rather than an application "
                    "form. Apply from the employer's own careers site, or sign "
                    "in to that site yourself first.",
                    reason=InterventionReason.LOGIN_REQUIRED,
                    job_id=packet.job.id,
                    url=packet.job.url,
                )

            plan = adapter.plan(
                fields,
                profile=self._profile,
                resume_path=packet.resume_path,
                captcha_present=False,
            )
            if adapter is not fallback:
                generic_plan = fallback.plan(
                    await fallback.discover(target),
                    profile=self._profile,
                    resume_path=packet.resume_path,
                    captcha_present=False,
                )
                if len(generic_plan.entries) > len(plan.entries):
                    plan = generic_plan

            suggestions: list[Any] = []
            askable = [
                f for f in plan.unmapped
                if f.label and len(f.label) > 8 and f.kind is not FieldKind.FILE
            ]
            if self._answerer is not None and askable:
                try:
                    suggestions = await self._answerer.answer(
                        [(f.label, f.options) for f in askable], job=packet.job
                    )
                except OmenError as exc:
                    log.warning("preflight.answerer_failed", error=str(exc))

            answered = {s.question for s in suggestions if s.is_usable}
            plan.unmapped = [f for f in plan.unmapped if f.label not in answered]

            open_questions = from_fill(plan, suggestions, packet.job)
        finally:
            await driver.close()

        log.info(
            "preflight.done",
            job_id=packet.job.id,
            unknown=len(open_questions),
            required_unknown=sum(1 for q in open_questions if q.required),
        )
        return open_questions

    async def fill(
        self,
        packet: ApplicationPacket,
        *,
        driver: Any,
        wait_for_user: Any,
    ) -> FillOutcome:
        """Open the posting, fill what can be filled, and hand it over.

        The browser is forced visible: the user has to see what was
        entered before anything is sent under their name. Submission is
        never performed here - the run ends with the form populated and
        the window open.

        Args:
            packet: The staged application.
            driver: An unstarted :class:`BrowserDriver`.
            wait_for_user: Blocking callback returning once the user is
                finished with the browser.

        Returns:
            A :class:`FillOutcome` describing what happened.

        Raises:
            SiteError: If the site has no form adapter.
        """
        # The site adapter knows that site's stable ids; the generic one
        # matches any form by label. Whichever finds more fields wins,
        # because a company hosting its own hand-built form has none of
        # the ids the site adapter looks for.
        adapter = (FORM_ADAPTERS.get(packet.job.site) or GenericForm)()
        fallback = GenericForm()

        await driver.start(headless=False)
        try:
            context = await driver.new_context()
            page = await context.new_page()
            await driver.goto(page, packet.job.url)
            # Greenhouse renders its form after hydration; querying too
            # early finds an empty document and reports every field as
            # missing.
            await page.wait_for_timeout(3000)

            # Companies hosting the posting on their own careers site
            # embed the Greenhouse form in an iframe, so the form lives one
            # frame down from the page we navigated to.
            target = (
                adapter.form_frame(page) if hasattr(adapter, "form_frame") else page
            )
            if hasattr(adapter, "reveal_form"):
                await adapter.reveal_form(target)

            captcha = await _detect_captcha(page, adapter)

            def build(chosen: Any, discovered: list[Any]) -> Any:
                return chosen.plan(
                    discovered,
                    profile=self._profile,
                    resume_path=packet.resume_path,
                    captcha_present=captcha,
                )

            self._current_job = packet.job
            fields = await adapter.discover(target)
            plan = build(adapter, fields)

            # Compare what each adapter can actually FILL, not what it can
            # see. Both find the same inputs on a hand-built form; the
            # site adapter recognises almost none of them because it
            # matches on ids the form does not have.
            if adapter is not fallback:
                generic_fields = await fallback.discover(target)
                generic_plan = build(fallback, generic_fields)
                if len(generic_plan.entries) > len(plan.entries):
                    log.info(
                        "form.using_generic",
                        site=packet.job.site,
                        site_fills=len(plan.entries),
                        generic_fills=len(generic_plan.entries),
                    )
                    adapter, plan = fallback, generic_plan
            failures = await adapter.apply_plan(target, plan)

            # Anything the rules could not map goes to the model, which
            # answers only where the resume evidences it and refuses
            # otherwise. The refusals are what reach the user.
            if self._answerer is not None and plan.unmapped:
                suggestions = await self._answer_unmapped(target, plan, adapter)
            else:
                suggestions = []

            screenshot = await driver.capture_failure(page, f"{packet.job.site}-filled")

            if not plan.entries and plan.blockers:
                # Nothing was filled and something is wrong with the page.
                # Telling the user the form is ready would send them to a
                # browser window with nothing in it.
                raise InterventionRequired(
                    plan.blockers[0],
                    reason=InterventionReason.UNEXPECTED_LAYOUT,
                    job_id=packet.job.id,
                    url=packet.job.url,
                    screenshot=str(screenshot) if screenshot else None,
                )

            if packet.application is not None:
                packet.application.status = ApplicationStatus.FORM_FILLED
                self._uow.applications.update(packet.application)

            log.info(
                "apply.filled",
                job_id=packet.job.id,
                filled=len(plan.entries),
                failures=len(failures),
            )

            # Blocks with the browser open. Everything from here - the
            # CAPTCHA, the remaining questions, the submit button - is
            # the user's. An async callback is awaited and handed the
            # page, which lets a caller watch for the confirmation and
            # stop waiting the moment the application lands.
            if inspect.iscoroutinefunction(wait_for_user):
                await wait_for_user(page)
            else:
                wait_for_user()

            # Read the page the user was left on. Greenhouse and most ATS
            # replace the form with a confirmation, so this is real
            # evidence about whether the submission landed - reported as
            # evidence, never used to record the outcome on its own.
            landed_url = page.url
            confirmation = await _read_confirmation(page)
            if confirmation.confirmed:
                confirmation.screenshot = await driver.capture_failure(
                    page, f"{packet.job.site}-confirmation"
                )
            await context.close()
        finally:
            await driver.close()

        return FillOutcome(
            plan=plan,
            failures=failures,
            screenshot=screenshot,
            final_url=landed_url,
            suggestions=suggestions,
            confirmation=confirmation,
        )

    async def _answer_unmapped(self, target: Any, plan: Any, adapter: Any) -> list[Any]:
        """Ask the model to answer what the rules could not map.

        Only usable answers are entered. An answer the model could not
        evidence is left in the plan as the user's to complete.
        """
        askable = [
            f for f in plan.unmapped
            if f.label and len(f.label) > 8 and f.kind is not FieldKind.FILE
        ]
        if not askable:
            return []

        try:
            suggestions = await self._answerer.answer(
                [(f.label, f.options) for f in askable], job=self._current_job
            )
        except OmenError as exc:
            log.warning("apply.answerer_failed", error=str(exc))
            return []

        by_label = {s.question: s for s in suggestions}
        entered = 0
        for field_ in askable:
            suggestion = by_label.get(field_.label)
            if suggestion is None or not suggestion.is_usable:
                continue
            try:
                await adapter.apply_plan(
                    target,
                    _single_entry_plan(field_, suggestion.answer),
                )
                entered += 1
                plan.unmapped.remove(field_)
            except Exception as exc:
                log.warning(
                    "apply.suggestion_failed", label=field_.label[:40], error=str(exc)
                )

        log.info("apply.answered", asked=len(askable), entered=entered)
        return suggestions

    def _latest_resume(self, job: Job) -> Path | None:
        """Return the newest generated resume for a job, if any."""
        if job.id is None:
            return None
        documents = self._uow.documents.list_for_job(job.id)
        if not documents:
            return None
        newest = max(documents, key=lambda doc: doc.version)
        return Path(newest.path)

    def _answers(self) -> dict[str, str]:
        """Build the reusable answers most application forms ask for."""
        personal = self._profile.personal
        prefs = self._profile.preferences
        address = personal.address

        answers = {
            "Full name": personal.full_name,
            "Email": personal.email,
            "Phone": personal.phone,
            "Location": ", ".join(p for p in (address.city, address.country) if p),
            "LinkedIn": self._profile.links.linkedin,
            # Stored as a float to allow "2.5 years", but a whole number
            # must not be pasted into a form as "18.0".
            "Years of experience": f"{prefs.years_of_experience:g}",
            "Notice period": f"{prefs.notice_period_days} days",
            "Work authorisation": prefs.work_authorization,
            "Needs sponsorship": "Yes" if prefs.requires_visa_sponsorship else "No",
            "Willing to relocate": "Yes" if prefs.willing_to_relocate else "No",
        }
        if prefs.expected_salary:
            answers["Expected salary"] = f"{prefs.expected_salary:,.0f} {prefs.currency}"
        if prefs.current_salary:
            answers["Current salary"] = f"{prefs.current_salary:,.0f} {prefs.currency}"

        return {k: v for k, v in answers.items() if v}


# Phrases an ATS shows once an application is in. Deliberately specific:
# "thank you" alone appears on plenty of pages that submitted nothing.
_CONFIRMATION_MARKERS = (
    "application submitted",
    "application received",
    "we have received your application",
    "we've received your application",
    "thank you for applying",
    "thanks for applying",
    "your application has been",
    "successfully submitted",
    "application complete",
)

_FORM_STILL_PRESENT = ("submit application", "first name", "resume/cv")


@dataclass(slots=True)
class Confirmation:
    """Evidence about whether a submission actually landed.

    Args:
        confirmed: A confirmation message was found on the page.
        form_still_present: The form is still showing, which usually means
            nothing was sent.
        matched: The phrase that was matched.
        url: Where the browser ended up.
        screenshot: The confirmation page, captured as a record.
    """

    confirmed: bool = False
    form_still_present: bool = False
    matched: str = ""
    url: str = ""
    screenshot: Path | None = None

    @property
    def verdict(self) -> str:
        """A short human-readable reading of the evidence."""
        if self.confirmed:
            return f"confirmation found: {self.matched!r}"
        if self.form_still_present:
            return "the form is still on screen - it looks unsent"
        return "no confirmation found, and the form is gone - unclear"


async def watch_for_confirmation(
    page: Any, *, timeout_seconds: float = 1800, poll_seconds: float = 4
) -> Confirmation:
    """Wait until the page shows a confirmation, or the timeout expires.

    Lets a caller keep the browser open exactly as long as it is useful:
    the window closes the moment the application lands rather than
    sitting for the full timeout.

    Args:
        page: The page the user is working in.
        timeout_seconds: How long to keep waiting.
        poll_seconds: Gap between checks.

    Returns:
        The last :class:`Confirmation` read.
    """
    import asyncio

    elapsed = 0.0
    result = Confirmation(url=getattr(page, "url", "") or "")
    while elapsed < timeout_seconds:
        result = await _read_confirmation(page)
        if result.confirmed:
            log.info("apply.confirmation_seen", matched=result.matched)
            return result
        await asyncio.sleep(poll_seconds)
        elapsed += poll_seconds
    log.info("apply.wait_expired", seconds=timeout_seconds)
    return result


async def _read_confirmation(page: Any) -> Confirmation:
    """Look for evidence that the application was submitted.

    Never decides the outcome. The user is still asked; this only tells
    them what the page says, because inferring submission from a page and
    recording it as fact corrupts the history whenever the guess is wrong.
    """
    result = Confirmation(url=getattr(page, "url", "") or "")
    try:
        body = (await page.inner_text("body")).lower()
    except Exception:
        return result

    for marker in _CONFIRMATION_MARKERS:
        if marker in body:
            result.confirmed = True
            result.matched = marker
            break

    result.form_still_present = sum(
        1 for marker in _FORM_STILL_PRESENT if marker in body
    ) >= 2
    return result


async def _detect_captcha(page: Any, adapter: Any) -> bool:
    """Ask the adapter about CAPTCHAs, falling back to a page scan.

    The generic adapter has no site knowledge, so the check has to work
    without it. A page that cannot be inspected is assumed guarded:
    wrongly claiming a CAPTCHA costs one manual submit, wrongly claiming
    none could mean a silent failure.
    """
    if hasattr(adapter, "has_captcha"):
        return await adapter.has_captcha(page)
    try:
        return bool(
            await page.evaluate(
                "() => !!document.querySelector('[id^=g-recaptcha], .g-recaptcha, "
                "iframe[src*=recaptcha], iframe[src*=hcaptcha], .h-captcha')"
            )
        )
    except Exception:
        return True


def _single_entry_plan(field_: Any, value: str) -> FillPlan:
    """Wrap one field and value as a plan, so the adapter can enter it."""
    plan = FillPlan()
    plan.entries.append(PlannedEntry(field_, value, source="answered from resume"))
    return plan


__all__ = [
    "ApplicationPacket",
    "ApplyService",
    "Confirmation",
    "FillOutcome",
    "watch_for_confirmation",
    "SubmitMode",
]
