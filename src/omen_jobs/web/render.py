"""HTML rendering for the dashboard.

Server-side rendering with no build step, no framework, and no external
assets. Everything is inlined so the page works with no network at all,
which matters for a tool whose whole point is running locally.
"""

from __future__ import annotations

import html
from typing import Any

from omen_jobs.models.analysis import JobAnalysis
from omen_jobs.models.job import Job

STYLES = """
:root {
  color-scheme: light dark;
  --bg: #fbfbfd; --panel: #ffffff; --ink: #16181d; --muted: #6b7280;
  --line: #e6e8ec; --accent: #2563eb;
  --good: #128a4d; --ok: #2563eb; --warn: #b45309; --dim: #9aa1ab;
  --good-bg: #e7f6ee; --ok-bg: #e8effd; --warn-bg: #fdf3e3; --dim-bg: #f1f2f4;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #0f1115; --panel: #171a21; --ink: #e8eaee; --muted: #9aa1ab;
    --line: #262b34; --accent: #6ea8fe;
    --good: #4ade80; --ok: #6ea8fe; --warn: #fbbf24; --dim: #6b7280;
    --good-bg: #10291c; --ok-bg: #14213a; --warn-bg: #2b2110; --dim-bg: #1c2028;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0; background: var(--bg); color: var(--ink);
  font: 15px/1.55 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
}
.wrap { max-width: 1080px; margin: 0 auto; padding: 32px 20px 72px; }
header { display: flex; align-items: baseline; gap: 14px; margin-bottom: 6px; }
h1 { font-size: 21px; margin: 0; letter-spacing: -0.01em; }
.sub { color: var(--muted); font-size: 13px; margin-bottom: 26px; }
a { color: var(--accent); text-decoration: none; }
a:hover { text-decoration: underline; }

.tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
         gap: 12px; margin-bottom: 26px; }
.tile { background: var(--panel); border: 1px solid var(--line); border-radius: 10px;
        padding: 14px 16px; }
.tile .n { font-size: 25px; font-weight: 600; letter-spacing: -0.02em; }
.tile .l { color: var(--muted); font-size: 12px; text-transform: uppercase;
           letter-spacing: .05em; margin-top: 2px; }

.pipe { display: flex; flex-wrap: wrap; gap: 8px; align-items: center;
        background: var(--panel); border: 1px solid var(--line);
        border-radius: 10px; padding: 14px 16px; margin-bottom: 26px; }
.step { font-size: 13px; }
.step b { font-size: 15px; }
.arrow { color: var(--dim); }
.pending { color: var(--muted); font-style: italic; font-size: 12px; }

h2 { font-size: 14px; text-transform: uppercase; letter-spacing: .06em;
     color: var(--muted); margin: 30px 0 10px; }

.card { background: var(--panel); border: 1px solid var(--line);
        border-radius: 10px; overflow: hidden; }
table { width: 100%; border-collapse: collapse; }
th { text-align: left; font-size: 11px; text-transform: uppercase;
     letter-spacing: .05em; color: var(--muted); font-weight: 600;
     padding: 11px 14px; border-bottom: 1px solid var(--line); }
td { padding: 12px 14px; border-bottom: 1px solid var(--line); vertical-align: top; }
tr:last-child td { border-bottom: none; }
tr:hover td { background: color-mix(in srgb, var(--accent) 4%, transparent); }
.t-title { font-weight: 550; }
.t-meta { color: var(--muted); font-size: 12.5px; margin-top: 2px; }

.score { font-weight: 650; font-variant-numeric: tabular-nums; font-size: 15px; }
.badge { display: inline-block; padding: 2px 9px; border-radius: 999px;
         font-size: 11.5px; font-weight: 600; white-space: nowrap; }
.b-good { background: var(--good-bg); color: var(--good); }
.b-ok   { background: var(--ok-bg);   color: var(--ok); }
.b-warn { background: var(--warn-bg); color: var(--warn); }
.b-dim  { background: var(--dim-bg);  color: var(--dim); }

.empty { padding: 34px 18px; text-align: center; color: var(--muted); }
.empty code { background: var(--dim-bg); padding: 2px 7px; border-radius: 5px;
              font-size: 13px; }

.detail { background: var(--panel); border: 1px solid var(--line);
          border-radius: 10px; padding: 20px 22px; margin-bottom: 16px; }
.detail h3 { margin: 0 0 4px; font-size: 18px; }
.summary { font-size: 15px; margin: 14px 0 18px; }
.cols { display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 20px; }
.cols h4 { font-size: 11.5px; text-transform: uppercase; letter-spacing: .05em;
           color: var(--muted); margin: 0 0 7px; }
.cols ul { margin: 0; padding-left: 17px; }
.cols li { margin-bottom: 5px; font-size: 14px; }
.chips { display: flex; flex-wrap: wrap; gap: 6px; }
.chip { background: var(--dim-bg); padding: 3px 9px; border-radius: 6px; font-size: 12.5px; }
.jd { white-space: pre-wrap; font-size: 13.5px; color: var(--muted);
      max-height: 340px; overflow-y: auto; border-top: 1px solid var(--line);
      margin-top: 18px; padding-top: 14px; }
.back { font-size: 13px; display: inline-block; margin-bottom: 16px; }
.foot { color: var(--muted); font-size: 12px; margin-top: 30px; text-align: center; }
"""


def _e(value: Any) -> str:
    """Escape a value for HTML."""
    return html.escape(str(value if value is not None else ""))


def _band(score: float | None) -> tuple[str, str]:
    """Return the CSS class and colour variable for a score."""
    if score is None:
        return "b-dim", "var(--dim)"
    if score >= 85:
        return "b-good", "var(--good)"
    if score >= 70:
        return "b-ok", "var(--ok)"
    if score >= 50:
        return "b-warn", "var(--warn)"
    return "b-dim", "var(--dim)"


_VERDICT_LABELS = {
    "strong_apply": ("strong apply", "b-good"),
    "apply": ("apply", "b-ok"),
    "stretch": ("stretch", "b-warn"),
    "skip": ("skip", "b-dim"),
}


def page(title: str, body: str) -> str:
    """Wrap body content in the full HTML document."""
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>{_e(title)}</title><style>{STYLES}</style></head>"
        f"<body><div class='wrap'>{body}"
        "<div class='foot'>OMEN Jobs &middot; reading "
        "<code>data/omen.db</code> &middot; refresh after "
        "<code>omen search</code> or <code>omen analyze</code></div>"
        "</div></body></html>"
    )


def dashboard(
    *,
    stats: Any,
    rows: list[tuple[Job, JobAnalysis | None]],
    threshold: float,
    analysed_count: int,
    tailored_count: int = 0,
    applied_today: int = 0,
    applied_total: int = 0,
) -> str:
    """Render the main dashboard page.

    Args:
        stats: Tracker statistics.
        rows: Jobs paired with their latest analysis, if any.
        threshold: The configured application threshold.
        analysed_count: How many jobs carry an analysis.
        tailored_count: How many jobs have a generated resume.
        applied_today: Applications sent today, however they were sent.
        applied_total: Applications sent in total.

    Returns:
        A complete HTML document.
    """
    total = len(rows)
    scored = [a for _, a in rows if a is not None]
    passing = [a for a in scored if a.is_recommended(threshold)]
    avg = sum(a.score for a in scored) / len(scored) if scored else None

    tiles = "".join(
        f"<div class='tile'><div class='n'>{_e(n)}</div><div class='l'>{_e(l)}</div></div>"
        for n, l in (
            (total, "jobs found"),
            (analysed_count, "analysed"),
            (len(passing), f"clear {threshold:.0f}"),
            (tailored_count, "resumes ready"),
            (f"{avg:.0f}" if avg is not None else "&mdash;", "avg score"),
            (f"{applied_today}/{stats.daily_limit}", "applied today"),
            (applied_total, "applied total"),
        )
    ).replace("&amp;mdash;", "&mdash;")

    # The pipeline is shown honestly: a stage that does not exist yet says
    # so, rather than displaying a zero that reads as "none yet" when the
    # truth is "this feature is not built".
    pipeline = (
        f"<div class='pipe'>"
        f"<span class='step'>Found <b>{total}</b></span><span class='arrow'>&rarr;</span>"
        f"<span class='step'>Analysed <b>{analysed_count}</b></span>"
        f"<span class='arrow'>&rarr;</span>"
        f"<span class='step'>Recommended <b>{len(passing)}</b></span>"
        f"<span class='arrow'>&rarr;</span>"
        f"<span class='step'>Tailored <b>{tailored_count}</b></span>"
        f"<span class='arrow'>&rarr;</span>"
        f"<span class='step pending'>Applying &mdash; not built</span>"
        f"</div>"
    )

    if not rows:
        table = (
            "<div class='card'><div class='empty'>"
            "<p>No jobs yet.</p>"
            "<p>Run <code>omen search</code> to poll the configured company boards.</p>"
            "</div></div>"
        )
    else:
        body_rows = []
        for job, analysis in rows:
            score = analysis.score if analysis else None
            cls, colour = _band(score)
            if analysis is not None:
                label, badge_cls = _VERDICT_LABELS.get(
                    analysis.recommendation.value, (analysis.recommendation.value, "b-dim")
                )
                verdict = f"<span class='badge {badge_cls}'>{_e(label)}</span>"
                score_cell = (
                    f"<span class='score' style='color:{colour}'>{score:.0f}</span>"
                )
            else:
                verdict = "<span class='badge b-dim'>not analysed</span>"
                score_cell = "<span class='score' style='color:var(--dim)'>&mdash;</span>"

            body_rows.append(
                "<tr>"
                f"<td>{score_cell}</td>"
                f"<td>{verdict}</td>"
                f"<td><div class='t-title'>"
                f"<a href='/job/{job.id}'>{_e(job.title)}</a></div>"
                f"<div class='t-meta'>{_e(job.company)} &middot; "
                f"{_e(job.location or 'location not stated')} &middot; "
                f"{_e(job.site)}</div></td>"
                f"<td><a href='{_e(job.url)}' target='_blank' rel='noopener'>posting &nearr;</a></td>"
                "</tr>"
            )
        table = (
            "<div class='card'><table>"
            "<thead><tr><th>Score</th><th>Verdict</th><th>Role</th><th></th></tr></thead>"
            f"<tbody>{''.join(body_rows)}</tbody></table></div>"
        )

    hint = ""
    if total and analysed_count < total:
        hint = (
            f"<p class='sub'>{total - analysed_count} job(s) not yet scored &mdash; "
            "run <code>omen analyze</code>.</p>"
        )

    body = (
        "<header><h1>OMEN Jobs</h1></header>"
        "<div class='sub'>Local job search dashboard</div>"
        f"<div class='tiles'>{tiles}</div>"
        f"{pipeline}"
        "<div class='sub' style='margin:6px 0 14px'>""<a href='/applied'>See all applications &rarr;</a></div>"
        "<h2>Jobs</h2>"
        f"{hint}{table}"
    )
    return page("OMEN Jobs", body)


def job_detail(
    job: Job, analysis: JobAnalysis | None, documents: list[Any] | None = None
) -> str:
    """Render the detail page for one job.

    Args:
        job: The job.
        analysis: Its latest analysis, if scored.
        documents: Generated documents for this job, newest first.

    Returns:
        A complete HTML document.
    """
    head = (
        "<a class='back' href='/'>&larr; all jobs</a>"
        "<div class='detail'>"
        f"<h3>{_e(job.title)}</h3>"
        f"<div class='t-meta'>{_e(job.company)} &middot; "
        f"{_e(job.location or 'location not stated')} &middot; "
        f"{_e(job.work_mode.value)} &middot; via {_e(job.site)}</div>"
        f"<p style='margin:12px 0 0'><a href='{_e(job.url)}' target='_blank' "
        "rel='noopener'>Open the original posting &nearr;</a></p>"
        "</div>"
    )

    if analysis is None:
        verdict_block = (
            "<div class='detail'><div class='empty'>"
            "<p>This job has not been analysed yet.</p>"
            "<p>Run <code>omen analyze</code> to score it against your resume.</p>"
            "</div></div>"
        )
    else:
        label, badge_cls = _VERDICT_LABELS.get(
            analysis.recommendation.value, (analysis.recommendation.value, "b-dim")
        )
        _, colour = _band(analysis.score)

        def block(heading: str, items: list[str]) -> str:
            if not items:
                return ""
            lis = "".join(f"<li>{_e(i)}</li>" for i in items)
            return f"<div><h4>{_e(heading)}</h4><ul>{lis}</ul></div>"

        chips = ""
        if analysis.matched_keywords:
            chips = (
                "<div style='margin-top:18px'><h4>Matched terms</h4>"
                "<div class='chips'>"
                + "".join(f"<span class='chip'>{_e(k)}</span>" for k in analysis.matched_keywords)
                + "</div></div>"
            )

        verdict_block = (
            "<div class='detail'>"
            f"<div style='display:flex;align-items:center;gap:14px'>"
            f"<span class='score' style='font-size:34px;color:{colour}'>"
            f"{analysis.score:.0f}</span>"
            f"<span class='badge {badge_cls}'>{_e(label)}</span>"
            f"<span class='t-meta'>scored by {_e(analysis.model_name)}</span></div>"
            f"<p class='summary'>{_e(analysis.summary)}</p>"
            "<div class='cols'>"
            + block("Strengths", analysis.strengths)
            + block("Weaknesses", analysis.weaknesses)
            + block("Missing skills", analysis.missing_skills)
            + "</div>"
            + chips
            + "</div>"
        )

    docs_block = ""
    if documents:
        rows = []
        for doc in documents:
            path = getattr(doc, "path", None)
            missing = "" if (path and path.exists()) else " <span class='chip'>file missing</span>"
            rows.append(
                f"<li>v{_e(doc.version)} &mdash; <code>{_e(path.name if path else '?')}</code>"
                f"{missing}</li>"
            )
        docs_block = (
            "<div class='detail'><h4>Tailored resumes</h4>"
            f"<ul style='margin:8px 0 0;padding-left:18px'>{''.join(rows)}</ul>"
            "<p class='t-meta' style='margin-top:12px'>"
            "Versions are never overwritten, so the exact file sent to a company "
            "stays recoverable.</p></div>"
        )
    elif analysis is not None:
        docs_block = (
            "<div class='detail'><h4>Tailored resumes</h4>"
            "<p class='t-meta' style='margin-top:8px'>None yet &mdash; run "
            "<code>omen tailor --job {}</code>.</p></div>".format(job.id)
        )

    jd = (
        f"<div class='detail'><h4>Job description</h4>"
        f"<div class='jd'>{_e(job.description)}</div></div>"
        if job.description
        else ""
    )

    return page(f"{job.title} - OMEN Jobs", head + verdict_block + docs_block + jd)


__all__ = ["dashboard", "job_detail", "page"]


# The outcomes an application can reach, in the order they happen. Used
# for the filter bar and to colour each row.
OUTCOMES: tuple[tuple[str, str, str], ...] = (
    ("all", "All", "#94a3b8"),
    ("applied", "Applied", "#60a5fa"),
    ("interview_scheduled", "Interview Scheduled", "#fbbf24"),
    ("interview_round", "Interview Round", "#a78bfa"),
    ("offer", "Offer", "#4ade80"),
    ("rejected", "Rejected", "#f87171"),
)


def applied_page(
    entries: list[dict[str, Any]],
    *,
    active: str = "all",
    today_only: bool = False,
) -> str:
    """Render the applications page.

    Separate from the job list because the questions are different. The
    job list asks what is worth applying to; this asks what happened to
    what was sent, and mixing them buried the second in the first.

    Args:
        entries: Dicts with job, outcome, evidence, remarks, when.
        active: The outcome currently filtered to, or "all".
        today_only: Whether the list is restricted to today.

    Returns:
        A complete HTML document.
    """
    colours = {key: colour for key, _, colour in OUTCOMES}
    counts: dict[str, int] = {}
    for entry in entries:
        counts[entry["outcome"]] = counts.get(entry["outcome"], 0) + 1

    def link(key: str, label: str) -> str:
        count = len(entries) if key == "all" else counts.get(key, 0)
        query = f"?status={key}" + ("&today=1" if today_only else "")
        style = (
            f"background:{colours.get(key, '#94a3b8')}22;"
            f"color:{colours.get(key, '#94a3b8')};"
            "border:1px solid currentColor;"
            if key == active
            else "color:#94a3b8;border:1px solid #33415555;"
        )
        return (
            f"<a href='/applied{query}' class='pill' "
            f"style='{style}text-decoration:none;margin-right:6px;display:inline-block;"
            f"padding:4px 10px;border-radius:999px'>{_e(label)} {count}</a>"
        )

    filters = "".join(link(key, label) for key, label, _ in OUTCOMES)

    scope = (
        f"<a href='/applied?status={active}' class='sub'>show all time</a>"
        if today_only
        else f"<a href='/applied?status={active}&today=1' class='sub'>today only</a>"
    )

    shown = [e for e in entries if active == "all" or e["outcome"] == active]

    rows = []
    for entry in shown:
        job = entry["job"]
        colour = colours.get(entry["outcome"], "#94a3b8")
        label = entry["outcome"].replace("_", " ").title()
        link_html = (
            f"<a href='{_e(job.url)}' target='_blank' rel='noopener'>posting &#8599;</a>"
            if job.url
            else ""
        )
        rows.append(
            "<tr>"
            f"<td><span class='pill' style='color:{colour}'>{_e(label)}</span></td>"
            f"<td><b>{_e(job.company or '')}</b>"
            f"<div class='sub'>{_e(job.title or '')}</div></td>"
            f"<td class='sub'>{_e(entry.get('when', ''))}</td>"
            f"<td class='sub'>{_e(entry.get('remarks') or entry.get('evidence', ''))}</td>"
            f"<td>{link_html}</td>"
            "</tr>"
        )

    table = (
        "<div class='card'><table>"
        "<thead><tr><th>Status</th><th>Role</th><th>When</th>"
        "<th>Remarks</th><th></th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table></div>"
        if rows
        else "<div class='card'><p class='sub'>Nothing here yet.</p></div>"
    )

    body = (
        "<header><h1>Applications</h1></header>"
        "<div class='sub'><a href='/'>&larr; back to jobs</a></div>"
        f"<div style='margin:16px 0 8px'>{filters}</div>"
        f"<div class='sub' style='margin-bottom:12px'>{scope}</div>"
        f"{table}"
    )
    return page("Applications", body)
