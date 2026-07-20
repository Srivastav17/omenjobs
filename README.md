# OMEN Jobs

A local-first AI job search and application assistant. Everything runs on
your machine: SQLite for storage, Ollama for inference, Playwright for the
browser. Nothing is sent to a third-party service.

## Status

**Phase 1 complete** — configuration, logging, storage, domain models,
tracking, and CLI. No browser or AI layer yet; those arrive in later phases
and plug into the seams built here.

## Setup

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\omen.exe init
```

Then fill in your details:

```powershell
Copy-Item config\profile.example.yaml config\profile.yaml   # then edit it
Copy-Item .env.example .env                                  # optional
```

Put your master resume at `config/resume.md` (or point
`documents.master_resume` in `config/config.yaml` elsewhere).

## Commands

| Command | Purpose |
|---|---|
| `omen init` | Create directories, migrate the database, check setup |
| `omen status` | Dashboard: jobs, applications, quota |
| `omen config` | Show effective configuration after all overrides |
| `omen db status` | Database location, tables, row counts, migrations |
| `omen db migrate` | Apply pending migrations |
| `omen profile show` | Display the loaded user profile |
| `omen profile validate` | Validate a profile file |

## Architecture

```
src/omen_jobs/
  core/        paths, clock, logging, exception hierarchy
  config/      settings (YAML + .env + env vars) and user profile
  models/      domain models: Job, Application, Document, JobAnalysis
  storage/     SQLite, migrations, repositories, unit of work
  tracker/     dashboard aggregation, daily quota enforcement
  context.py   composition root - wires everything together
  cli.py       Typer command surface
```

Layers depend downward only. Repositories are the sole holders of SQL, so
everything above them is testable without a database. `AppContext` is the
single composition root; nothing else constructs its own dependencies.

### Configuration precedence

Highest first: explicit arguments → environment variables → `.env` →
`config/config.yaml` → model defaults. Nested keys use `__`, so
`OMEN_BROWSER__HEADLESS=true` overrides `browser.headless`.

### Design decisions worth knowing

- **Jobs are keyed on `(site, external_id)`**, normalised to lowercase in
  both the model and the repository. Re-running a search upserts instead of
  duplicating, and a re-scrape never overwrites a score, status, note, or
  an already-extracted description.
- **Documents and analyses are append-only.** Regenerating creates a new
  version, so the exact resume sent to a company stays recoverable.
- **Analyses store the job's content hash**, so an edited posting is
  detected and re-scored rather than silently trusted.
- **Timestamps are UTC everywhere**, which keeps the daily quota
  unambiguous across DST and travel.
- **`InterventionRequired` is a first-class outcome, not an error.**
  CAPTCHA, MFA, an unknown field, or a validation error stops the run,
  preserves state, and hands control back to you.

### Submission policy

`submit_mode` is resolved per site, falling back to the global default:

- `assisted` — we fill the form, **you** review and click submit
- `auto_after_review` — we fill the form, show a preview, and submit only
  after you explicitly approve

ATS sites (Greenhouse, Lever, Ashby) default to `auto_after_review`.
LinkedIn, Indeed, and Naukri default to `assisted`, because automated
submission conflicts with their terms of service. This project does not
implement fingerprint spoofing, mouse-path simulation, or CAPTCHA solving.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

The suite uses in-memory SQLite and a temporary project root — no network,
no touching your real data.
