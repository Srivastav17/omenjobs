"""Command-line interface.

Phase 1 exposes setup, inspection, and dashboard commands. Search, analyse,
and apply commands arrive with the site and AI layers in later phases; the
command surface is designed so those slot in without restructuring.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from omen_jobs import __version__
from omen_jobs.context import AppContext
from omen_jobs.core.exceptions import OmenError
from omen_jobs.core.paths import resolve_paths

app = typer.Typer(
    name="omen",
    help="OMEN Jobs - a local AI job search and application assistant.",
    no_args_is_help=True,
    add_completion=False,
)
db_app = typer.Typer(name="db", help="Database inspection and migration.", no_args_is_help=True)
profile_app = typer.Typer(name="profile", help="User profile inspection.", no_args_is_help=True)
app.add_typer(db_app)
app.add_typer(profile_app)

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
