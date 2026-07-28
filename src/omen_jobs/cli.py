"""Command-line interface.

Phase 1 exposes setup, inspection, and dashboard commands. Search, analyse,
and apply commands arrive with the site and AI layers in later phases; the
command surface is designed so those slot in without restructuring.
"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import replace
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from omen_jobs import __version__
from omen_jobs.browser.driver import BrowserDriver
from omen_jobs.browser.login import LOGIN_TARGETS, interactive_login
from omen_jobs.apply import ApplyService
from omen_jobs.context import AppContext
from omen_jobs.core.exceptions import OmenError
from omen_jobs.core.paths import resolve_paths
from omen_jobs.models.job import JobStatus
from omen_jobs.search import SearchReport, SearchService
from omen_jobs.sites.base import SearchCriteria
from omen_jobs.sites.registry import (
    PLANNED,
    PLUGINS,
    build_enabled_plugins,
    build_plugin,
)

app = typer.Typer(
    name="omen",
    help="OMEN Jobs - a local AI job search and application assistant.",
    no_args_is_help=True,
    add_completion=False,
)
db_app = typer.Typer(name="db", help="Database inspection and migration.", no_args_is_help=True)
profile_app = typer.Typer(name="profile", help="User profile inspection.", no_args_is_help=True)
auth_app = typer.Typer(
    name="auth", help="Saved browser logins for social sign-in sites.", no_args_is_help=True
)
app.add_typer(db_app)
app.add_typer(profile_app)
app.add_typer(auth_app)

console = Console()
error_console = Console(stderr=True)


def _load_context() -> AppContext:
    """Build the application context, exiting cleanly on failure.

    Returns:
        An initialised :class:`AppContext`.

    Raises:
        typer.Exit: With code 1 if configuration is invalid.
    """
    try:
        return AppContext.create()
    except OmenError as exc:
        error_console.print(f"[bold red]Configuration error:[/] {exc}")
        raise typer.Exit(code=1) from exc


@app.callback()
def main() -> None:
    """OMEN Jobs command-line interface."""


@app.command()
def version() -> None:
    """Print the installed version."""
    console.print(f"OMEN Jobs [bold cyan]{__version__}[/] (Python {sys.version.split()[0]})")


@app.command()
def init() -> None:
    """Create runtime directories, apply migrations, and check setup.

    Safe to run repeatedly. This is the first command to run after cloning.
    """
    paths = resolve_paths()
    paths.ensure()
    console.print(f"[green]OK[/] runtime directories under {paths.data_dir}")

    context = _load_context()
    applied = context.uow.database.migrate()
    if applied:
        for name in applied:
            console.print(f"[green]OK[/] applied migration {name}")
    else:
        console.print("[green]OK[/] database schema up to date")

    profile_path = paths.config_dir / "profile.yaml"
    if not profile_path.is_file():
        console.print(
            f"[yellow]TODO[/] create {profile_path.name}: "
            "copy config/profile.example.yaml and fill it in"
        )
    else:
        try:
            context.profile
            console.print("[green]OK[/] user profile valid")
        except OmenError as exc:
            console.print(f"[red]FAIL[/] user profile invalid: {exc}")

    resume = context.settings.master_resume_path
    if not resume.is_file():
        console.print(f"[yellow]TODO[/] add your master resume at {resume}")
    else:
        console.print(f"[green]OK[/] master resume found at {resume}")

    console.print("\n[bold]Setup complete.[/] Run [cyan]omen status[/] to see the dashboard.")
    context.close()


@app.command()
def status() -> None:
    """Show the dashboard: jobs, applications, and quota."""
    context = _load_context()
    stats = context.tracker.stats()

    summary = Table(show_header=False, box=None, padding=(0, 2))
    summary.add_column(style="dim")
    summary.add_column(style="bold")
    summary.add_row("Total jobs found", str(stats.total_jobs))
    summary.add_row("High-match jobs", str(stats.high_match_jobs))
    summary.add_row(
        "Average AI score",
        f"{stats.average_score:.1f}" if stats.average_score is not None else "-",
    )
    summary.add_row("Applications submitted", str(stats.submitted))
    summary.add_row("Applications pending", str(stats.pending))
    summary.add_row("Needs your attention", str(stats.needs_intervention))
    summary.add_row("Interviews", str(stats.interviews))
    summary.add_row("Rejected", str(stats.rejected))
    summary.add_row("Offers", str(stats.offers))
    summary.add_row(
        "Today's quota", f"{stats.submitted_today} / {stats.daily_limit} used"
    )
    if stats.unresolved_errors:
        summary.add_row("[red]Unresolved errors[/]", str(stats.unresolved_errors))

    console.print(Panel(summary, title="OMEN Jobs", border_style="cyan"))

    if stats.jobs_by_status:
        breakdown = Table(title="Jobs by status", header_style="bold cyan")
        breakdown.add_column("Status")
        breakdown.add_column("Count", justify="right")
        for name, count in sorted(stats.jobs_by_status.items()):
            breakdown.add_row(name, str(count))
        console.print(breakdown)

    context.close()


@app.command()
def search(
    site: Annotated[
        str | None,
        typer.Option("--site", "-s", help="Search only this site, instead of all enabled ones."),
    ] = None,
    limit: Annotated[
        int | None,
        typer.Option("--limit", "-n", help="Override the per-site result cap."),
    ] = None,
) -> None:
    """Search enabled sites for jobs and store what they return."""
    context = _load_context()
    settings = context.settings

    try:
        if site:
            plugins = [build_plugin(site, settings)]
        else:
            plugins = build_enabled_plugins(settings)
    except OmenError as exc:
        error_console.print(f"[bold red]Site error:[/] {exc}")
        context.close()
        raise typer.Exit(code=1) from exc

    if not plugins:
        error_console.print(
            "[yellow]No searchable sites are enabled.[/] "
            "Enable one under `sites` in config/config.yaml."
        )
        context.close()
        raise typer.Exit(code=1)

    criteria = context.search_criteria()
    if limit is not None:
        criteria = replace(criteria, max_results=limit)

    service = SearchService(context.uow, plugins)
    names = ", ".join(p.slug for p in plugins)
    console.print(f"Searching [bold]{names}[/] ...")

    try:
        report = asyncio.run(_run_search(service, criteria))
    except OmenError as exc:
        error_console.print(f"[bold red]Search failed:[/] {exc}")
        context.close()
        raise typer.Exit(code=1) from exc

    table = Table(title="Search results", header_style="bold cyan")
    table.add_column("Site")
    table.add_column("Found", justify="right")
    table.add_column("New", justify="right")
    table.add_column("Status")
    for result in report.results:
        table.add_row(
            result.slug,
            str(result.found),
            str(result.new),
            "[green]ok[/]" if result.ok else f"[red]{result.error}[/]",
        )
    console.print(table)

    if report.total_found == 0 and not report.failed_sites:
        console.print(
            "\n[yellow]Nothing matched.[/] The ATS sites poll per-company boards, "
            "so check that `boards` is populated for them in config/config.yaml, "
            "and that your `search.keywords` are not too narrow."
        )
    else:
        console.print(
            f"\n[bold]{report.total_new}[/] new of [bold]{report.total_found}[/] "
            "found. Run [bold]omen status[/] for the dashboard."
        )

    context.close()


async def _run_search(service: SearchService, criteria: SearchCriteria) -> SearchReport:
    """Run a search and release plugin resources afterwards."""
    try:
        return await service.run(criteria)
    finally:
        await service.close()


@app.command()
def analyze(
    limit: Annotated[
        int, typer.Option("--limit", "-n", help="Maximum jobs to analyse.")
    ] = 50,
    force: Annotated[
        bool,
        typer.Option("--force", help="Re-analyse jobs that already have a current score."),
    ] = False,
) -> None:
    """Score stored jobs against your resume using the configured model."""
    context = _load_context()

    try:
        service = context.analysis_service()
    except OmenError as exc:
        error_console.print(f"[bold red]Cannot analyse:[/] {exc}")
        context.close()
        raise typer.Exit(code=1) from exc

    pending = service.pending(limit=limit, force=force)
    if not pending:
        console.print(
            "[yellow]Nothing to analyse.[/] Every stored job with a description "
            "already has a current score. Run [bold]omen search[/] for more jobs, "
            "or [bold]omen analyze --force[/] to re-score."
        )
        context.close()
        return

    console.print(
        f"Analysing [bold]{len(pending)}[/] job(s) with "
        f"[bold]{context.settings.ai.models.analysis}[/] ..."
    )

    try:
        report = asyncio.run(_run_analysis(service, limit, force))
    except OmenError as exc:
        error_console.print(f"[bold red]Analysis failed:[/] {exc}")
        context.close()
        raise typer.Exit(code=1) from exc

    table = Table(title="Analysis results", header_style="bold cyan")
    table.add_column("Score", justify="right")
    table.add_column("Verdict")
    table.add_column("Title")
    table.add_column("Company")

    ordered = sorted(report.analysed, key=lambda pair: pair[1].score, reverse=True)
    for job, analysis in ordered:
        table.add_row(
            _score_markup(analysis.score),
            _verdict_markup(analysis.recommendation.value),
            job.title[:44],
            job.company[:18],
        )
    console.print(table)

    threshold = context.settings.application.min_score_to_apply
    passing = report.recommended(threshold)
    console.print(
        f"\n[bold]{len(passing)}[/] of [bold]{report.total_analysed}[/] "
        f"cleared the {threshold:.0f} threshold."
    )
    if report.failed:
        error_console.print(f"[yellow]{len(report.failed)} job(s) could not be analysed.[/]")
    console.print("Run [bold]omen ui[/] to read the full reasoning in a browser.")

    context.close()


async def _run_analysis(service: Any, limit: int, force: bool) -> Any:
    """Run analysis and release the AI client afterwards."""
    try:
        return await service.run(limit=limit, force=force)
    finally:
        await service.close()


def _score_markup(score: float) -> str:
    """Colour a score by band so a scan reads at a glance."""
    if score >= 85:
        return f"[bold green]{score:.0f}[/]"
    if score >= 70:
        return f"[green]{score:.0f}[/]"
    if score >= 50:
        return f"[yellow]{score:.0f}[/]"
    return f"[dim]{score:.0f}[/]"


def _verdict_markup(verdict: str) -> str:
    """Colour a recommendation consistently with the score bands."""
    return {
        "strong_apply": "[bold green]strong apply[/]",
        "apply": "[green]apply[/]",
        "stretch": "[yellow]stretch[/]",
        "skip": "[dim]skip[/]",
    }.get(verdict, verdict)


@app.command()
def tailor(
    job_id: Annotated[
        int | None,
        typer.Option("--job", "-j", help="Tailor for one specific job id."),
    ] = None,
    limit: Annotated[
        int, typer.Option("--limit", "-n", help="Maximum resumes to generate.")
    ] = 5,
) -> None:
    """Generate a resume tailored to each recommended job."""
    context = _load_context()

    try:
        service = context.document_service()
    except OmenError as exc:
        error_console.print(f"[bold red]Cannot tailor:[/] {exc}")
        context.close()
        raise typer.Exit(code=1) from exc

    if job_id is not None:
        job = context.uow.jobs.get(job_id)
        if job is None:
            error_console.print(f"[bold red]No job with id {job_id}.[/]")
            context.close()
            raise typer.Exit(code=1)
        jobs = [job]
    else:
        jobs = context.uow.jobs.list_by_status(JobStatus.QUEUED, limit=limit)

    if not jobs:
        threshold = context.settings.application.min_score_to_apply
        console.print(
            f"[yellow]No queued jobs.[/] Only jobs scoring {threshold:.0f}+ are "
            "queued. Run [bold]omen analyze[/] first, or target one directly with "
            "[bold]omen tailor --job <id>[/]."
        )
        context.close()
        return

    console.print(
        f"Tailoring [bold]{len(jobs)}[/] resume(s) with "
        f"[bold]{context.settings.ai.models.generation}[/] ..."
    )

    try:
        results = asyncio.run(_run_tailoring(service, jobs))
    except OmenError as exc:
        error_console.print(f"[bold red]Tailoring failed:[/] {exc}")
        context.close()
        raise typer.Exit(code=1) from exc

    table = Table(title="Generated resumes", header_style="bold cyan")
    table.add_column("Job")
    table.add_column("Company")
    table.add_column("v", justify="right")
    table.add_column("Skills", justify="right")
    table.add_column("JD cover", justify="right")
    table.add_column("Verdict")

    for result in results:
        review = result.review
        if not result.is_ready_to_send:
            verdict = "[bold red]do not send[/]"
        elif review.warnings:
            verdict = f"[yellow]{len(review.warnings)} warning(s)[/]"
        else:
            verdict = "[green]ready[/]"

        coverage = review.jd_skill_coverage
        coverage_markup = (
            f"[green]{coverage:.0%}[/]"
            if coverage >= 0.8
            else f"[yellow]{coverage:.0%}[/]"
            if coverage >= 0.5
            else f"[red]{coverage:.0%}[/]"
        )

        table.add_row(
            result.job.title[:30],
            result.job.company[:14],
            str(result.record.version),
            str(len(result.tailored.skills)),
            coverage_markup,
            verdict,
        )
    console.print(table)

    for result in results:
        problems = result.report.problems
        findings = result.review.sorted_findings()
        if not problems and not findings:
            continue

        console.print(f"\n[bold]{result.job.company}[/] - {result.job.title[:52]}")
        if result.review.overall:
            console.print(f"  [dim]{result.review.overall}[/]")

        for problem in problems:
            console.print(f"  [bold red]FABRICATION[/] {problem}")

        for finding in findings:
            label = {
                "blocking": "[bold red]BLOCKING[/]",
                "warning": "[yellow]WARNING [/]",
                "suggestion": "[dim]SUGGEST [/]",
            }[finding.severity.value]
            console.print(f"  {label} [dim]({finding.category})[/] {finding.message}")
            if finding.fix:
                console.print(f"            [dim]-> {finding.fix}[/]")

    unsendable = [r for r in results if not r.is_ready_to_send]
    if unsendable:
        error_console.print(
            f"\n[bold red]{len(unsendable)} resume(s) should not be sent as-is.[/]"
        )

    console.print(f"\nWritten to [bold]{context.settings.generated_dir}[/]")
    console.print("Run [bold]omen ui[/] to review them alongside each posting.")
    context.close()


async def _run_tailoring(service: Any, jobs: list[Any]) -> list[Any]:
    """Generate resumes sequentially, releasing the client afterwards."""
    try:
        results = []
        for job in jobs:
            results.append(await service.generate(job))
        return results
    finally:
        await service.close()


@app.command()
def apply(
    job_id: Annotated[int, typer.Option("--job", "-j", help="Job id to apply to.")],
    fill: Annotated[
        bool,
        typer.Option(
            "--fill",
            help="Drive a browser and fill the form, where the site is supported.",
        ),
    ] = False,
    open_browser: Annotated[
        bool, typer.Option("--open/--no-open", help="Open the posting in a browser.")
    ] = True,
) -> None:
    """Stage an application, optionally filling the form for you.

    Nothing is ever submitted for you. With --fill the form is populated
    and the browser handed over; you check every value, complete anything
    left blank, and click submit yourself.
    """
    context = _load_context()

    job = context.uow.jobs.get(job_id)
    if job is None:
        error_console.print(f"[bold red]No job with id {job_id}.[/]")
        context.close()
        raise typer.Exit(code=1)

    service = ApplyService(
        context.uow, context.tracker, context.profile, context.settings
    )

    try:
        packet = service.prepare(job)
    except OmenError as exc:
        error_console.print(f"[bold red]Cannot apply:[/] {exc}")
        context.close()
        raise typer.Exit(code=1) from exc

    console.print(
        Panel(
            f"[bold]{job.title}[/]\n{job.company} · {job.location or 'location not stated'}\n\n"
            f"[dim]{job.url}[/]",
            title=f"Applying · score {job.ai_score:.0f}" if job.ai_score else "Applying",
            border_style="cyan",
        )
    )

    if packet.resume_path:
        console.print(f"\n[bold]Resume to attach[/]\n  {packet.resume_path}")
    for warning in packet.warnings:
        error_console.print(f"\n[bold yellow]![/] {warning}")

    answers = Table(title="Your answers", header_style="bold cyan", show_lines=False)
    answers.add_column("Field")
    answers.add_column("Value")
    for label, value in packet.answers.items():
        answers.add_row(label, value)
    console.print()
    console.print(answers)

    # The configured mode describes what automation is *permitted* on this
    # site. No form filling exists yet, so saying "auto_after_review" here
    # without that caveat would promise something the tool cannot do.
    mode = context.settings.submit_mode_for(job.site)
    console.print(
        f"\n[dim]Form filling is not implemented, so this is assisted "
        f"regardless of the configured mode for {job.site} ({mode.value}). "
        "You fill the form and click submit.[/]"
    )

    if fill:
        driver = BrowserDriver.from_settings(
            context.settings.browser, context.paths.screenshots_dir
        )

        def wait_for_user() -> None:
            typer.prompt(
                "\nFinish the form in the browser, then press Enter",
                default="",
                show_default=False,
                prompt_suffix=" ",
            )

        console.print("\nOpening the form and filling what it can ...")
        try:
            outcome = asyncio.run(
                service.fill(packet, driver=driver, wait_for_user=wait_for_user)
            )
        except OmenError as exc:
            error_console.print(f"[bold red]Could not fill the form:[/] {exc}")
            context.close()
            raise typer.Exit(code=1) from exc

        filled = Table(title="Filled for you", header_style="bold cyan")
        filled.add_column("Field")
        filled.add_column("Value")
        for entry in outcome.plan.entries:
            value = entry.value
            if len(value) > 46:
                value = "..." + value[-43:]
            filled.add_row(entry.field.label or entry.field.selector, value)
        console.print()
        console.print(filled)

        if outcome.plan.unmapped:
            console.print("\n[bold]Left for you[/] (no confident answer available):")
            for field_ in outcome.plan.unmapped:
                mark = "[red]required[/]" if field_.required else "[dim]optional[/]"
                console.print(f"  {mark} {field_.label or field_.selector}")

        for failure in outcome.failures:
            error_console.print(f"[yellow]Could not fill:[/] {failure}")

        for blocker in outcome.plan.blockers:
            console.print(f"\n[bold yellow]Stopped here:[/] {blocker}")

        if outcome.screenshot:
            console.print(f"\n[dim]Screenshot of the filled form: {outcome.screenshot}[/]")

    elif open_browser:
        import webbrowser

        webbrowser.open(job.url)
        console.print("\nOpened the posting in your browser.")

    console.print()

    # The page is evidence, not a decision: it seeds the default answer so
    # the common case is one keypress, but the user still confirms.
    default_answer = False
    confirmation = getattr(locals().get("outcome", None), "confirmation", None)
    if confirmation is not None:
        console.print(f"[dim]Page check: {confirmation.verdict}[/]")
        if confirmation.screenshot:
            console.print(f"[dim]Saved: {confirmation.screenshot}[/]")
        default_answer = confirmation.confirmed

    submitted = typer.confirm(
        "Did you submit the application?", default=default_answer
    )

    if submitted:
        service.mark_submitted(packet)
        remaining = context.tracker.remaining_today() - 1
        console.print(
            f"[green]Recorded.[/] {max(0, remaining)} application(s) left in "
            "today's quota."
        )
    else:
        service.mark_abandoned(packet)
        console.print(
            "[dim]Left as a draft, so this job will be offered again.[/]"
        )

    context.close()


@app.command()
def ui(
    port: Annotated[int, typer.Option("--port", "-p", help="Port to serve on.")] = 8787,
    host: Annotated[str, typer.Option("--host", help="Address to bind.")] = "127.0.0.1",
    open_browser: Annotated[
        bool, typer.Option("--open/--no-open", help="Open a browser automatically.")
    ] = True,
) -> None:
    """Serve the dashboard in a browser."""
    from omen_jobs.web.server import serve

    context = _load_context()
    url = f"http://{host}:{port}"
    console.print(
        Panel(
            f"Dashboard running at [bold cyan]{url}[/]\n\n"
            "Press Ctrl+C to stop.",
            title="OMEN Jobs UI",
            border_style="cyan",
        )
    )
    try:
        serve(context, host=host, port=port, open_browser=open_browser)
    except KeyboardInterrupt:
        console.print("\nStopped.")
    finally:
        context.close()


@auth_app.command("login")
def auth_login(
    site: Annotated[str, typer.Argument(help="Site to log into, e.g. linkedin.")],
) -> None:
    """Log into a site by hand and save the session for later runs."""
    context = _load_context()
    slug = site.strip().lower()

    if slug not in LOGIN_TARGETS:
        known = ", ".join(sorted(LOGIN_TARGETS))
        error_console.print(f"[bold red]No login flow for {slug!r}.[/] Known: {known}")
        context.close()
        raise typer.Exit(code=1)

    console.print(
        Panel(
            "A browser window will open at the site's login page.\n\n"
            "Sign in however you normally do - Google, SSO, a password manager, "
            "a security key. Nothing is typed for you and no password is stored.\n\n"
            "[bold]When you are fully signed in, come back here and press Enter.[/]",
            title=f"Logging into {slug}",
            border_style="cyan",
        )
    )

    driver = BrowserDriver.from_settings(
        context.settings.browser, context.paths.screenshots_dir
    )

    def wait_for_user() -> None:
        typer.prompt(
            "Press Enter once you are signed in",
            default="",
            show_default=False,
            prompt_suffix=" ",
        )

    try:
        saved = asyncio.run(
            interactive_login(
                slug,
                driver=driver,
                store=context.sessions,
                wait_for_user=wait_for_user,
            )
        )
    except OmenError as exc:
        error_console.print(f"[bold red]Login failed:[/] {exc}")
        context.close()
        raise typer.Exit(code=1) from exc

    if saved:
        console.print(f"[green]Session saved.[/] {slug} stays logged in for later runs.")
    else:
        error_console.print(
            "[yellow]No session captured.[/] The browser held no cookies, which "
            "usually means sign-in did not complete. Try again."
        )
        context.close()
        raise typer.Exit(code=1)

    context.close()


@auth_app.command("status")
def auth_status() -> None:
    """Show which sites have a saved login session."""
    context = _load_context()
    store = context.sessions

    table = Table(title="Saved sessions", header_style="bold cyan")
    table.add_column("Site")
    table.add_column("Saved")
    table.add_column("State")

    for slug in sorted(LOGIN_TARGETS):
        stamp = store.saved_at(slug)
        if stamp is None:
            table.add_row(slug, "-", "[dim]not logged in[/]")
        elif store.is_stale(slug):
            table.add_row(
                slug, stamp.strftime("%Y-%m-%d"), "[yellow]stale - log in again[/]"
            )
        else:
            table.add_row(slug, stamp.strftime("%Y-%m-%d"), "[green]active[/]")

    console.print(table)
    context.close()


@auth_app.command("logout")
def auth_logout(
    site: Annotated[str, typer.Argument(help="Site whose session to delete.")],
) -> None:
    """Delete a saved login session."""
    context = _load_context()
    if context.sessions.delete(site.strip().lower()):
        console.print(f"[green]Deleted[/] the saved session for {site}.")
    else:
        console.print(f"No saved session for {site}.")
    context.close()


# Outcomes an application can be moved to. Kept in sync with the page's
# filters so a status set here is one the applications view can show.
_OUTCOMES = {
    "applied": "application.confirmed",
    "rejected": "application.rejected",
    "interview": "application.interview_scheduled",
    "scheduled": "application.interview_scheduled",
    "round": "application.interview_round",
    "offer": "application.offer",
}


@app.command()
def outcome(
    company: str = typer.Argument(..., help="Company name, or part of it."),
    status: str = typer.Argument(
        ..., help="applied | rejected | interview | round | offer"
    ),
    remark: str = typer.Option("", "--note", "-n", help="A note to keep with it."),
) -> None:
    """Record what happened to an application.

    For when the outcome is known from somewhere this tool cannot read -
    a phone call, a recruiter's message, an email while the mailbox is
    not connected. The company name is matched against applied jobs; if
    more than one matches, the choices are shown rather than guessed.
    """
    from omen_jobs.models.job import JobStatus
    from omen_jobs.models.records import ActivityLog

    action = _OUTCOMES.get(status.lower())
    if action is None:
        console.print(
            f"[red]Unknown status '{status}'.[/red] "
            f"Use one of: {', '.join(_OUTCOMES)}"
        )
        raise typer.Exit(1)

    context = _load_context()
    applied = context.uow.jobs.list_by_status(JobStatus.APPLIED, limit=500)
    needle = company.strip().lower()
    matches = [j for j in applied if needle in (j.company or "").lower()]

    if not matches:
        console.print(
            f"[yellow]No applied job matches '{company}'.[/yellow] "
            "Only applied jobs can take an outcome."
        )
        raise typer.Exit(1)
    if len(matches) > 1:
        console.print(f"[yellow]'{company}' matches several - be more specific:[/yellow]")
        for job in matches:
            console.print(f"  - {job.company}: {job.title}")
        raise typer.Exit(1)

    job = matches[0]
    with context.uow.transaction():
        context.uow.activity.record(
            ActivityLog(
                job_id=job.id,
                site="manual",
                action=action,
                detail=remark or f"Set to {status} by hand.",
            )
        )

    label = action.split(".", 1)[1].replace("_", " ")
    console.print(f"[green]{job.company}[/green] - {job.title}: [bold]{label}[/bold]")
    if remark:
        console.print(f"  note: {remark}")


@app.command()
def forms() -> None:
    """Show application forms the browser extension has seen.

    The extension can see forms this tool cannot reach on its own -
    anything behind a login. It reports each one here, so what is open in
    the browser is visible from the terminal without being described.
    """
    import json as _json
    from pathlib import Path as _Path

    context = _load_context()
    path = _Path(context.settings.paths.data_dir) / "forms_seen.json"

    try:
        history = _json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        console.print(
            "[yellow]No forms recorded yet.[/yellow] The extension reports a "
            "form when one opens - check it is loaded and 'omen ui' is running."
        )
        return

    table = Table(title="Forms seen in the browser", header_style="bold cyan")
    table.add_column("Seen", style="dim")
    table.add_column("Fields", justify="right")
    table.add_column("Page")

    for entry in history[:15]:
        table.add_row(
            entry.get("seen_at", "")[:16].replace("T", " "),
            str(len(entry.get("fields", []))),
            (entry.get("title") or entry.get("url", ""))[:70],
        )
    console.print(table)

    if history:
        newest = history[0]
        console.print("")
        console.print(f"[dim]{newest.get('url', '')}[/dim]")
        labels = [f for f in newest.get("fields", []) if f]
        if labels:
            console.print("[bold]Fields on the most recent:[/bold]")
            for label in labels[:25]:
                console.print(f"  - {label}")


@app.command()
def sites() -> None:
    """List site plugins and what each one can do."""
    context = _load_context()
    settings = context.settings

    table = Table(title="Sites", header_style="bold cyan")
    table.add_column("Site")
    table.add_column("Enabled")
    table.add_column("Discovery")
    table.add_column("Boards", justify="right")
    table.add_column("Login")

    for slug in sorted(set(PLUGINS) | set(PLANNED) | set(settings.sites)):
        site_config = settings.site(slug)
        enabled = "[green]yes[/]" if site_config.enabled else "[dim]no[/]"

        plugin_class = PLUGINS.get(slug)
        if plugin_class is None:
            discovery = "[yellow]not built yet[/]"
            boards = "-"
            login = "-"
        else:
            caps = plugin_class.capabilities
            discovery = "[green]API[/]" if not caps.needs_browser else "browser"
            if caps.board_based:
                count = len(site_config.boards)
                boards = (
                    str(count) if count else "[red]0 - none configured[/]"
                )
            else:
                boards = "n/a"
            login = "required" if caps.needs_login else "not needed"

        table.add_row(slug, enabled, discovery, boards, login)

    console.print(table)
    console.print(
        "\n[dim]Greenhouse, Lever, and Ashby host one board per company and have "
        "no global search. Add company slugs under `sites.<name>.boards`.[/]"
    )
    context.close()


@app.command()
def config() -> None:
    """Show the effective configuration after all overrides are applied."""
    context = _load_context()
    settings = context.settings

    table = Table(title="Effective configuration", header_style="bold cyan")
    table.add_column("Setting")
    table.add_column("Value")

    table.add_row("keywords", ", ".join(settings.search.keywords) or "-")
    table.add_row("locations", ", ".join(settings.search.locations) or "-")
    table.add_row("work modes", ", ".join(m.value for m in settings.search.work_modes))
    table.add_row("min score to apply", str(settings.application.min_score_to_apply))
    table.add_row("max applications/day", str(settings.application.max_per_day))
    table.add_row("global submit mode", settings.application.submit_mode.value)
    table.add_row(
        "AI provider", f"{settings.ai.provider} @ {settings.ai.resolved_base_url()}"
    )
    table.add_row("AI models", str(settings.ai.models.model_dump()))
    table.add_row("browser", f"{settings.browser.engine} (headless={settings.browser.headless})")
    table.add_row("database", str(settings.database_path))
    console.print(table)

    sites = Table(title="Sites", header_style="bold cyan")
    sites.add_column("Site")
    sites.add_column("Enabled")
    sites.add_column("Submit mode")
    for slug in sorted(settings.sites):
        cfg = settings.site(slug)
        sites.add_row(
            slug,
            "[green]yes[/]" if cfg.enabled else "[dim]no[/]",
            settings.submit_mode_for(slug).value,
        )
    console.print(sites)
    context.close()


@db_app.command("migrate")
def db_migrate() -> None:
    """Apply any pending database migrations."""
    context = _load_context()
    applied = context.uow.database.migrate()
    if applied:
        for name in applied:
            console.print(f"[green]applied[/] {name}")
    else:
        console.print("[dim]No pending migrations.[/]")
    context.close()


@db_app.command("status")
def db_status() -> None:
    """Show the database location, tables, and applied migrations."""
    context = _load_context()
    database = context.uow.database

    console.print(f"[bold]Path:[/] {database.path}")
    console.print(f"[bold]Exists:[/] {database.path.is_file()}")

    table = Table(title="Tables", header_style="bold cyan")
    table.add_column("Table")
    table.add_column("Rows", justify="right")
    for name in database.table_names():
        count = database.connect().execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
        table.add_row(name, str(count))
    console.print(table)

    migrations = database.applied_migrations()
    console.print(f"[bold]Migrations applied:[/] {', '.join(migrations) or 'none'}")
    context.close()


@profile_app.command("show")
def profile_show() -> None:
    """Display the loaded user profile."""
    context = _load_context()
    try:
        profile = context.profile
    except OmenError as exc:
        error_console.print(f"[bold red]Profile error:[/] {exc}")
        raise typer.Exit(code=1) from exc

    table = Table(title="User profile", header_style="bold cyan")
    table.add_column("Field")
    table.add_column("Value")
    table.add_row("Name", profile.personal.full_name)
    table.add_row("Email", profile.personal.email)
    table.add_row("Phone", profile.personal.phone or "-")
    table.add_row("Location", profile.personal.address.one_line() or "-")
    table.add_row("LinkedIn", profile.links.linkedin or "-")
    table.add_row("GitHub", profile.links.github or "-")
    table.add_row("Portfolio", profile.links.portfolio or "-")
    table.add_row("Skills", ", ".join(profile.skills) or "-")
    table.add_row("Experience entries", str(len(profile.experience)))
    table.add_row("Education entries", str(len(profile.education)))
    table.add_row("Notice period", f"{profile.preferences.notice_period_days} days")
    table.add_row(
        "Expected salary",
        f"{profile.preferences.expected_salary:,.0f} {profile.preferences.currency}"
        if profile.preferences.expected_salary
        else "-",
    )
    table.add_row("Work authorization", profile.preferences.work_authorization or "-")
    console.print(table)
    context.close()


@profile_app.command("validate")
def profile_validate(
    path: Annotated[
        Path | None,
        typer.Option("--path", help="Validate a specific profile file."),
    ] = None,
) -> None:
    """Validate a profile file without loading the rest of the application."""
    from omen_jobs.config.profile import load_profile

    try:
        profile = load_profile(path)
    except OmenError as exc:
        error_console.print(f"[bold red]Invalid:[/] {exc}")
        raise typer.Exit(code=1) from exc

    console.print(
        f"[green]Valid.[/] {profile.personal.full_name} - "
        f"{len(profile.experience)} experience entries, {len(profile.skills)} skills."
    )


if __name__ == "__main__":
    app()
