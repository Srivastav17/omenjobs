# OMEN Jobs

> **AI job-search and application agent. Local-first, human-in-the-loop.**

## The problem

A job search is mostly repetitive work: finding roles, judging fit, tailoring a resume, filling the same form again and again. Job seekers report spending around 46 hours on applications per search (2026 US survey). Most "auto-apply" tools fix that by removing the human, which means fabricated resume claims and applications sent in your name that you never reviewed.

## The product call

Automate the effort, keep the judgement. OMEN does the searching, scoring, tailoring and form-filling. It **never clicks submit** and **never invents experience**; every tailored resume is checked against your master resume before it can be used. Data stays on your machine, and the AI provider is your choice (OpenAI or local Ollama).

## How it works

`Discover` (Greenhouse, Lever, Ashby) → `Score` fit against your resume, with reasoning → `Tailor` a per-job resume → `Review` for fabrication and gaps → `Fill` the form, then hand the browser to you.

Built solo, end to end: product definition, architecture, AI evaluation guardrails and tests.

---

## Technical README


An AI job search and application assistant that runs on your machine.
SQLite for storage, Playwright for the browser, and your choice of AI
provider.

**On privacy:** by default, job descriptions and resume content are sent
to OpenAI for scoring and tailoring. Set `ai.provider: ollama` to keep
every token local instead — the seam is there and both are supported, but
the default is not private. Your data never goes anywhere else: storage,
logs, and sessions are all local files.

## Status

**Phase 1 complete** — configuration, logging, storage, domain models,
tracking, and CLI.

**Phase 2 complete** — job discovery. Greenhouse, Lever, and Ashby are
searchable through their public JSON APIs; the browser layer and persisted
social logins are built and ready for the sites that need them.

**Phase 3 complete** — AI scoring. Jobs are scored against your resume
with reasoning, and `omen ui` serves a local dashboard.

**Phase 4 complete** — resume tailoring. Per-job resumes are generated,
checked for fabrication, and rendered to ATS-readable PDF.

**Phase 5 complete** — pre-application review. Every tailored resume is
checked before it can be sent: contact details present, no section or
employer dropped, skills traceable to the master, and no skill the
posting asks for silently omitted.

**Phase 6 partial** — application forms. `omen apply --job N --fill`
opens the posting, fills what it can identify, and hands the browser
over. It never clicks submit; see below.

**Not built** — LinkedIn, Indeed, and Naukri discovery, and cover letter
generation.

### What this deliberately will not do

- **Submit an application.** The automation stops with the form filled
  and the browser open. Submitting is irreversible, goes to a real
  employer, and is a claim about who you are — so it stays a human
  action. Every run ends by asking whether you submitted, and records
  only what you say.
- **Solve CAPTCHAs.** Greenhouse forms carry a reCAPTCHA. Its presence
  is reported as a blocker, not worked around.
- **Guess at an answer.** A field with no matching fact in your profile
  is left blank and listed. That includes voluntary EEO questions, which
  are answered only from what you record yourself and are never inferred.

### Form filling: what actually works

| Form | Result |
|---|---|
| Greenhouse-hosted (Zenoti, PhonePe) | fills essentially completely |
| Greenhouse embedded in a company page (HighRadius) | 7 of 10 |
| Hand-built company forms (Okta) | 12 of 22 |
| Forms with react-select dropdowns (Degreed) | 15 of 20 |

Dropdowns do fill, including react-select ones. What stays empty is
narrower and mostly correct:

- **Questions with no recorded answer** — "do you have hands-on
  experience with X?" is a claim about your capability, so it is left for
  you rather than guessed.
- **Answers that are not among the options** — if your profile says
  "Company website" and the form offers only LinkedIn, Referral, and
  Other, nothing is selected. Record a value the form actually offers.
- **Anything personal that cannot be inferred** — pronouns, and the
  voluntary EEO questions unless you filled in `self_identification`.

## A typical run

```powershell
omen search                   # poll the configured company boards
omen analyze                  # score what was found against your resume
omen tailor                   # write a resume per job that cleared the bar
omen apply --job 3 --fill     # open it, fill it; you check and submit
omen ui                       # read the reasoning in a browser
```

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
| `omen search` | Search enabled sites and store what they return |
| `omen analyze` | Score stored jobs against your resume |
| `omen tailor` | Generate a tailored resume per recommended job |
| `omen apply --job N` | Stage an application; add `--fill` to fill the form |
| `omen ui` | Serve the dashboard at http://127.0.0.1:8787 |
| `omen sites` | List site plugins and what each one can do |
| `omen config` | Show effective configuration after all overrides |
| `omen auth login <site>` | Sign in by hand once; save the session |
| `omen auth status` | Which sites have a live saved session |
| `omen auth logout <site>` | Delete a saved session |
| `omen db status` | Database location, tables, row counts, migrations |
| `omen db migrate` | Apply pending migrations |
| `omen profile show` | Display the loaded user profile |
| `omen profile validate` | Validate a profile file |

## Job discovery

Greenhouse, Lever, and Ashby publish their listings as public JSON, so
discovery on those sites needs no browser at all.

**They host one board per company and have no global search.** There is no
"search Greenhouse for Python jobs" endpoint — only "list every job at
this company." So you tell OMEN which employers to watch:

```yaml
sites:
  greenhouse:
    enabled: true
    boards: ["stripe", "figma"]
```

The board slug is the last path segment of the company's careers URL
(`job-boards.greenhouse.io/stripe` → `stripe`). OMEN polls each board
concurrently and filters locally using your `search` settings. A board
that 404s is logged and skipped rather than failing the run.

With no boards configured, these sites have nothing to search — which is
why a fresh `omen search` returns zero until you add some.

## Resume tailoring

```powershell
omen tailor                  # every queued job
omen tailor --job 3          # one specific job
```

Each run writes a markdown and a PDF to `data/generated/`, named for the
company and role so the file is recognisable when you attach it.

**Nothing is invented.** The model may drop irrelevant bullets, reorder
them, and reword them in the posting's vocabulary — but every claim must
trace back to `config/resume.md`. That is enforced twice: the prompt
forbids it, and then `documents/guard.py` checks the output independently,
because a prompt is a request and this is the part with consequences.

The guard verifies that every figure in the tailored resume appears in
your master, and that employers, titles, and dates survive unchanged. A
resume that fails is still written but flagged, with each problem listed —
hiding the evidence would be worse than showing it.

**Versions are never overwritten.** Regenerating produces `-v2`, so the
exact file you sent a company in March is still recoverable in June.

The PDF is single-column with a real text layer. ATS parsers extract text,
and the things that make a resume look designed — columns, text boxes,
tables, graphics — are exactly what turn that extraction into garbage.

## Pre-application review

Every tailored resume is checked before it can be sent. Two passes:

**Structural**, in code, because these are facts rather than judgements:

- Contact details actually present in the *rendered* document
- No section missing — summary, experience, education, skills
- Every employer kept, so there is no unexplained gap in the timeline
- Recent roles not compressed to a single line
- Every listed skill traceable to your master resume
- **Skills the posting asks for that you have and the tailoring dropped**
  — the expensive mistake, since it is a match the ATS filter never sees.
  Reported as a coverage percentage.

**Editorial**, from the model, which sees your master resume, the posting,
and the tailored resume together. That context is what lets it say the
summary misses the point of this specific role.

Findings carry a severity. `BLOCKING` means do not send. Nothing is
rewritten — the review reports and you decide.

This exists because the first live run caught the model lifting
requirement phrases straight out of a posting and listing them as the
candidate's own skills: "Excellent communication and presentation
skills", "Ability to deal with ambiguity". None were in the master
resume. That is fabrication by copy-paste, and the numeric guard could
not see it.

## Applying

```powershell
omen apply --job 3            # stage: open the posting, show your answers
omen apply --job 3 --fill     # also fill the form, then hand it over
```

The application is recorded before the browser opens, so an interrupted
run leaves a trace rather than a silent gap. Guards that hold:

- The daily cap (`application.max_per_day`) is a limit, not a suggestion
- A second application to a role already submitted is refused
- **Submission is recorded only when you confirm it** — never inferred
  from a page, because a wrong guess corrupts both the quota and the
  history. Declining leaves the row a draft so the job is offered again.

Answers come from `config/profile.yaml`: personal details, links, and the
optional `screening` and `self_identification` blocks. Anything you leave
blank there stays blank on the form.

## Logging into LinkedIn, Indeed, and Naukri

These use social sign-in, so there is no password for OMEN to submit even
in principle. Instead you log in once by hand:

```powershell
omen auth login linkedin
```

A real browser opens. Sign in however you normally do — Google, SSO, a
password manager, a hardware key — then press Enter. The session is saved
to `data/sessions/<site>.json` and replayed on later runs. No credential
ever enters this project.

That session file is sensitive: anyone holding it can act as you on that
site until it expires. It lives under gitignored `data/`, and `omen auth
status` will tell you when one has gone stale.

## Architecture

```
src/omen_jobs/
  core/        paths, clock, logging, exception hierarchy
  config/      settings (YAML + .env + env vars) and user profile
  models/      domain models: Job, Application, Document, JobAnalysis
  storage/     SQLite, migrations, repositories, unit of work
  browser/     Playwright driver, persisted sessions, interactive login
  sites/       job source plugins and the registry that builds them
  sites/forms/ application form adapters: Greenhouse, and a generic
               label-matcher for hand-built company forms
  ai/          LLM client, job scoring, resume tailoring, resume review
  documents/   fabrication guard, PDF rendering, versioned storage
  tracker/     dashboard aggregation, daily quota enforcement
  web/         local dashboard served from the standard library
  search.py    runs site plugins and persists what they find
  analysis.py  scores stored jobs and records the results
  apply.py     stages applications, fills forms, records outcomes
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
- **A site that fails never fails the run.** A dead company board, a 500,
  or a plugin bug is recorded in the search report and skipped. Partial
  results from four sites beat no results because the fifth was down.
- **Postings arrive already extracted.** Every ATS board returns the full
  description with the listing, so a search yields jobs ready to analyse
  rather than a second round of fetches.
- **Undated postings are kept.** Some boards omit the publish date, and
  discarding those would silently lose an entire source.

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
