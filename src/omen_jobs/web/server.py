"""Local dashboard server.

The standard library's HTTP server, deliberately. A local read-only view
over a SQLite file does not justify a web framework dependency, and the
whole surface is three routes.

Binds to localhost by default. The database holds a resume, contact
details, and job history, so exposing it on a LAN interface is opt-in
rather than the default.
"""

from __future__ import annotations

import json
import threading
import os
import subprocess
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from pathlib import Path

from omen_jobs.core.exceptions import ConfigurationError
from omen_jobs.core.logging import get_logger
from omen_jobs.models.analysis import JobAnalysis
from omen_jobs.models.job import Job, JobStatus
from omen_jobs.models.records import ActivityLog
from omen_jobs.storage.unit_of_work import UnitOfWork
from omen_jobs.web import api, render

if TYPE_CHECKING:  # pragma: no cover
    from omen_jobs.context import AppContext

log = get_logger(__name__)


SHORT_TITLES = (
    ("principal product manager", "Principal-PM"),
    ("senior product manager", "Senior-PM"),
    ("lead product manager", "Lead-PM"),
    ("group product manager", "Group-PM"),
    ("associate director", "Assoc-Director-PM"),
    ("director of product", "Director-Product"),
    ("director product management", "Director-PM"),
    ("head of product", "Head-of-Product"),
    ("product manager", "PM"),
    ("product lead", "Product-Lead"),
)


def _attachment_name(profile: Any, job: Any) -> str:
    """Build the filename an employer will see.

    Generated filenames carry the full job title and a version suffix,
    which is useful on disk and far too long in an upload box - Phenom
    rejected one outright with "File name is too long".

    The name a recruiter sees should say who it is, where it was sent,
    and for what: "Gaurav-Phenom-Principal-PM.pdf".
    """
    import re

    first = (getattr(getattr(profile, "personal", None), "first_name", "") or "Resume")

    company = re.sub(r"[^A-Za-z0-9]+", "-", str(getattr(job, "company", "") or "")).strip("-")
    company = re.sub(r"-(Inc|Ltd|Limited|LLC|Pvt|Private|India|Global|Technologies)$", "", company, flags=re.I)

    title = str(getattr(job, "title", "") or "").lower()
    role = ""
    for needle, short in SHORT_TITLES:
        if needle in title:
            role = short
            break
    if not role and title:
        # Unknown title: keep the first three words and drop any req id.
        words = [w for w in re.findall(r"[A-Za-z]+", title) if len(w) > 1][:3]
        role = "-".join(w.capitalize() for w in words)

    parts = [p for p in (first, company, role) if p]
    name = "-".join(parts)[:60]
    return f"{name}.pdf" if name else "Resume.pdf"


def collect_rows(uow: UnitOfWork) -> list[tuple[Job, JobAnalysis | None]]:
    """Load every job with its latest analysis, best score first.

    Unscored jobs sort last: the point of the list is to surface what is
    worth acting on, and an unscored job carries no signal yet.

    Args:
        uow: Unit of work to read through.

    Returns:
        Pairs of job and its latest analysis.
    """
    jobs: list[Job] = []
    for status in JobStatus:
        jobs.extend(uow.jobs.list_by_status(status, limit=500))

    seen: set[int] = set()
    rows: list[tuple[Job, JobAnalysis | None]] = []
    for job in jobs:
        if job.id is None or job.id in seen:
            continue
        seen.add(job.id)
        rows.append((job, uow.analyses.latest_for_job(job.id)))

    return sorted(
        rows,
        key=lambda pair: (pair[1] is None, -(pair[1].score if pair[1] else 0)),
    )


class _Handler(BaseHTTPRequestHandler):
    """Serves the dashboard. One instance per request."""

    context: AppContext  # injected by :func:`serve`

    def do_GET(self) -> None:  # noqa: N802 - name fixed by BaseHTTPRequestHandler
        """Route a GET request."""
        path = urlparse(self.path).path.rstrip("/") or "/"

        try:
            if path == "/":
                self._send_html(self._dashboard())
            elif path.startswith("/job/"):
                self._send_html(self._job(path.rsplit("/", 1)[-1]))
            elif path == "/api/answer":
                self._send_json({"error": "use POST"}, status=405)
            elif path == "/api/resume":
                self._send_resume(urlparse(self.path).query)
            elif path == "/applied":
                self._send_html(self._applied_page(urlparse(self.path).query))
            elif path == "/api/health":
                self._send_json({"ok": True, "service": "omen"})
            elif path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
            else:
                self._send_html(
                    render.page("Not found", "<h1>Not found</h1><a href='/'>Back</a>"),
                    status=404,
                )
        except Exception as exc:  # a dashboard must not die on one bad row
            log.exception("web.request_failed", path=path)
            self._send_html(
                render.page(
                    "Error",
                    f"<h1>Something broke</h1><pre>{type(exc).__name__}: {exc}</pre>"
                    "<a href='/'>Back</a>",
                ),
                status=500,
            )

    def _dashboard(self) -> str:
        """Render the index page."""
        uow = self.context.uow
        rows = collect_rows(uow)
        analysed = sum(1 for _, analysis in rows if analysis is not None)
        tailored = sum(
            1
            for job, _ in rows
            if job.id is not None and uow.documents.list_for_job(job.id)
        )
        return render.dashboard(
            stats=self.context.tracker.stats(),
            rows=rows,
            threshold=self.context.settings.application.min_score_to_apply,
            analysed_count=analysed,
            tailored_count=tailored,
            applied_today=sum(1 for e in self._applied_rows() if e['today']),
            applied_total=len(self._applied_rows()),
        )

    def _applied_page(self, query: str) -> str:
        """Render the applications page, filtered as asked."""
        from urllib.parse import parse_qs

        params = parse_qs(query)
        active = (params.get("status") or ["all"])[0]
        today_only = bool(params.get("today"))

        entries = self._applied_rows()
        if today_only:
            entries = [e for e in entries if e["today"]]
        return render.applied_page(entries, active=active, today_only=today_only)

    def _applied_rows(self) -> list[dict[str, Any]]:
        """Applied jobs with outcome, evidence, and when it happened.

        The outcome comes from the most recent ``application.*`` activity
        entry, so a status always has a record behind it that can be read
        back. Anything applied with no such entry reads as "applied",
        which is what the job status alone says.
        """
        from datetime import datetime, timezone

        today = datetime.now(timezone.utc).date()
        latest: dict[int, Any] = {}
        for entry in self.context.uow.activity.recent(limit=800):
            if not entry.action.startswith("application."):
                continue
            if entry.job_id is not None and entry.job_id not in latest:
                latest[entry.job_id] = entry

        out: list[dict[str, Any]] = []
        for job in self.context.uow.jobs.list_by_status(JobStatus.APPLIED, limit=500):
            entry = latest.get(job.id)
            outcome = "applied"
            if entry is not None:
                suffix = entry.action.split(".", 1)[1]
                # "confirmed" is how an application is recorded; as a
                # status it says nothing the list does not already say.
                outcome = "applied" if suffix == "confirmed" else suffix
            when = entry.created_at if entry is not None else None
            out.append(
                {
                    "job": job,
                    "outcome": outcome,
                    "evidence": entry.detail if entry is not None else "",
                    "remarks": "",
                    "when": when.strftime("%d %b %H:%M") if when else "",
                    "today": bool(when and when.date() == today),
                }
            )

        # Anything with an outcome sorts above the ones still waiting.
        order = {"offer": 0, "interview_round": 1, "interview_scheduled": 2, "rejected": 3}
        return sorted(
            out,
            key=lambda e: (order.get(e["outcome"], 9), (e["job"].company or "").lower()),
        )

    def do_POST(self) -> None:  # noqa: N802 - name fixed by the base class
        """Route a POST request from the browser extension.

        Without this the base handler answers every POST with 501, and
        the extension reports "Cannot reach OMEN" on a server that is in
        fact running - which is exactly how it looked when this method
        went missing.
        """
        route = urlparse(self.path).path.rstrip("/")

        if route == "/api/form-seen":
            self._record_form()
            return
        if route == "/api/applied":
            self._record_applied()
            return
        if route != "/api/answer":
            self._send_json({"error": "not found"}, status=404)
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
            fields = api.parse_request(self.rfile.read(length))
            resume = self._latest_resume_path()
            payload = api.answer_fields(
                fields, profile=self.context.profile, resume_path=resume
            )
            payload = self._add_resume_answers(payload)
        except Exception as exc:
            log.exception("web.api_failed")
            self._send_json({"error": f"{type(exc).__name__}: {exc}"}, status=500)
            return

        self._send_json(payload)

    def _record_form(self) -> None:
        """Note that the browser is sitting on an application form.

        The extension is the only thing that can see a form behind a
        login, so it says so here. Without this the user has to describe
        what is on screen, which is slow and lossy - and the whole point
        of the extension is that it is already looking at the page.

        Written to a file rather than kept in memory so it survives a
        restart and can be read by anything, including a person.
        """
        import json as _json
        from datetime import datetime, timezone

        try:
            length = int(self.headers.get("Content-Length", "0"))
            payload = _json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            self._send_json({"error": f"bad request: {exc}"}, status=400)
            return

        record = {
            "seen_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "url": str(payload.get("url", ""))[:500],
            "title": str(payload.get("title", ""))[:200],
            "fields": [str(f)[:120] for f in (payload.get("fields") or [])][:60],
        }

        path = Path(self.context.settings.paths.data_dir) / "forms_seen.json"
        try:
            history = _json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(history, list):
                history = []
        except (OSError, ValueError):
            history = []

        # Newest first, bounded. The same form re-announces on every
        # navigation within a multi-step wizard, so a long history is
        # mostly repeats of one application.
        history = [record] + [h for h in history if h.get("url") != record["url"]]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_json.dumps(history[:25], indent=2), encoding="utf-8")

        log.info("web.form_seen", url=record["url"], fields=len(record["fields"]))
        self._send_json({"ok": True, "recorded": len(record["fields"])})

    def _record_applied(self) -> None:
        """Mark a job applied, on evidence from a confirmation page.

        The extension only calls this when the page says the application
        was received. Nothing here infers submission from a form having
        been filled: a filled form is not a sent one, and a status of
        "applied" that is merely likely is worse than no status, because
        it silently removes the job from the queue.

        A confirmation that cannot be tied to a known job is recorded but
        applied to nothing - guessing which job it belongs to would put a
        wrong date against a real application.
        """
        import json as _json
        from datetime import datetime, timezone
        from urllib.parse import urlparse as _urlparse

        try:
            length = int(self.headers.get("Content-Length", "0"))
            payload = _json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            self._send_json({"error": f"bad request: {exc}"}, status=400)
            return

        url = str(payload.get("url", ""))
        evidence = str(payload.get("evidence", ""))[:200]
        host = (_urlparse(url).hostname or "").lower().removeprefix("www.")

        job = self._match_job(host, str(payload.get("title", "")))
        if job is None:
            log.info("web.applied_unmatched", host=host, evidence=evidence)
            self._send_json({"ok": True, "matched": False, "reason": "no job matched"})
            return

        if job.status is JobStatus.APPLIED:
            self._send_json({"ok": True, "matched": True, "already": True})
            return

        with self.context.uow.transaction():
            self.context.uow.jobs.update_status(job.id, JobStatus.APPLIED)
            self.context.uow.activity.record(
                ActivityLog(
                    job_id=job.id,
                    site=host,
                    action="application.confirmed",
                    detail=f"Confirmation page said: {evidence}",
                    context={"url": url[:400]},
                )
            )

        log.info("web.applied", job=job.id, company=job.company, evidence=evidence)
        self._send_json(
            {
                "ok": True,
                "matched": True,
                "job": job.id,
                "company": job.company,
                "when": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
        )

    def _match_job(self, host: str, title: str) -> Any:
        """Find the job a confirmation page belongs to, or None.

        Matched on the host the application was submitted to, then on a
        company name appearing in the page title. Both are evidence from
        the page itself; neither is a guess about which job was open.
        """
        from urllib.parse import urlparse as _urlparse

        if not host:
            return None

        candidates = []
        for status in (JobStatus.QUEUED, JobStatus.ANALYZED, JobStatus.EXTRACTED):
            candidates.extend(self.context.uow.jobs.list_by_status(status, limit=500))

        for job in candidates:
            job_host = (_urlparse(job.url or "").hostname or "").lower().removeprefix("www.")
            if job_host and (job_host == host or job_host.endswith("." + host) or host.endswith("." + job_host)):
                return job

        # The apply domain often differs from the posting domain - a
        # LinkedIn posting submits to the employer's own site - so the
        # company name is checked against both host and title.
        haystack = f"{host} {title}".lower()
        for job in candidates:
            company = (job.company or "").lower()
            key = "".join(ch for ch in company if ch.isalnum())
            if len(key) > 3 and key in haystack.replace(" ", "").replace("-", ""):
                return job
        return None

    def _add_resume_answers(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Ask the model about anything the rules left unanswered.

        Runs its own event loop because this handler is synchronous. A
        failure here is logged and swallowed: the rule answers are still
        worth returning, and a blank field the user notices beats a
        failed request they do not.
        """
        import asyncio

        try:
            answerer = self.context.form_answerer()
        except Exception as exc:
            log.warning("web.answerer_unavailable", error=str(exc))
            return payload

        try:
            return asyncio.run(api.answer_with_resume(payload, answerer=answerer))
        except Exception as exc:
            log.warning("web.resume_answers_failed", error=str(exc))
            return payload
        finally:
            try:
                asyncio.run(answerer.close())
            except Exception:
                pass

    def _send_resume(self, query: str) -> None:
        """Serve a generated resume so the extension can attach it.

        A page script cannot read a path off disk - browsers forbid it,
        and rightly. It can build a File from bytes it already holds, so
        the bytes are served here and assembled into a file object in the
        page. Same result as a manual attach, without the file dialog.
        """
        from urllib.parse import parse_qs

        params = parse_qs(query)
        wanted = (params.get("job") or [""])[0]

        path = None
        job = None
        if wanted.isdigit():
            job = self.context.uow.jobs.get(int(wanted))
            documents = self.context.uow.documents.list_for_job(int(wanted))
            if documents:
                newest = max(documents, key=lambda d: d.version)
                path = Path(newest.path)
        if path is None or not path.is_file():
            fallback = self._latest_resume_path()
            path = Path(fallback) if fallback else None

        if path is None or not path.is_file():
            self._send_json({"error": "no generated resume available"}, status=404)
            return

        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Omen-Filename", _attachment_name(self.context.profile, job))
        self._cors()
        self.send_header("Access-Control-Expose-Headers", "X-Omen-Filename")
        self.end_headers()
        self.wfile.write(data)
        log.info(
            "web.resume_served",
            name=_attachment_name(self.context.profile, job),
            bytes=len(data),
        )

    def _latest_resume_path(self) -> str:
        """Return the newest generated resume, or "" if none exists."""
        generated = self.context.settings.generated_dir
        pdfs = sorted(
            generated.glob("*.pdf"), key=lambda p: p.stat().st_mtime, reverse=True
        ) if generated.is_dir() else []
        return str(pdfs[0]) if pdfs else ""

    def do_OPTIONS(self) -> None:  # noqa: N802 - name fixed by the base class
        """Answer the browser's CORS preflight."""
        self.send_response(204)
        self._cors()
        self.end_headers()

    def _cors(self) -> None:
        """Allow the extension, which runs on the employer's origin."""
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _send_json(self, payload: dict[str, Any], *, status: int = 200) -> None:
        """Write a JSON response."""
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, body: str, *, status: int = 200) -> None:
        """Write an HTML response."""
        payload = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        # Local data, never cached: the whole point is seeing current state.
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, fmt: str, *args: Any) -> None:
        """Route access logs through structlog instead of stderr."""
        log.debug("web.request", detail=fmt % args)


def build_server(
    context: AppContext, *, host: str = "127.0.0.1", port: int = 8787
) -> ThreadingHTTPServer:
    """Construct the HTTP server without starting it.

    Args:
        context: The application context the handler reads through.
        host: Address to bind.
        port: Port to bind.

    Returns:
        A ready :class:`ThreadingHTTPServer`.
    """
    handler = type("Handler", (_Handler,), {"context": context})

    class Server(ThreadingHTTPServer):
        """Refuses to share a port with an already-running instance.

        ThreadingHTTPServer sets allow_reuse_address, and on Windows that
        lets a second process bind a port the first is already serving.
        Neither errors, and which one receives a given request is not
        defined. Four instances accumulated that way during development,
        and every check hit an arbitrary one - so a fix would appear to
        work, then appear to fail, with nothing in the code to explain it.

        Failing to start is the honest outcome: the port is taken.
        """

        allow_reuse_address = False

    return Server((host, port), handler)  # type: ignore[arg-type]


CHROME_PATHS = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
)


def _open_in_chrome(url: str) -> None:
    """Open the dashboard in Chrome, falling back to the default browser.

    The autofill extension is installed in Chrome, so opening the
    dashboard in whatever browser Windows considers default - Edge, on
    this machine - puts the dashboard and the extension in two different
    browsers. Every link followed from the dashboard then lands somewhere
    the extension cannot reach, which reads as the extension being broken.
    """
    import shutil

    chrome = shutil.which("chrome")
    if chrome is None:
        chrome = next((p for p in CHROME_PATHS if os.path.exists(p)), None)

    if chrome is None:
        log.info("web.chrome_not_found")
        webbrowser.open(url)
        return

    try:
        subprocess.Popen([chrome, url])
    except OSError as exc:
        log.warning("web.chrome_launch_failed", error=str(exc))
        webbrowser.open(url)


def serve(
    context: AppContext,
    *,
    host: str = "127.0.0.1",
    port: int = 8787,
    open_browser: bool = True,
) -> None:
    """Run the dashboard until interrupted.

    Args:
        context: The application context.
        host: Address to bind.
        port: Port to bind.
        open_browser: Whether to open a browser window on start.
    """
    try:
        server = build_server(context, host=host, port=port)
    except OSError as exc:
        raise ConfigurationError(
            f"Port {port} is already in use, so the dashboard did not start. "
            f"Another 'omen ui' is most likely still running - stop it, or "
            f"pass --port to use a different one. "
            f"The extension talks to {port}, so leaving a stale instance "
            f"there means it answers with whatever profile it loaded at "
            f"startup, not the current one."
        ) from exc

    url = f"http://{host}:{port}"
    log.info("web.serving", url=url)

    if open_browser:
        # Delayed so the server is accepting connections before the tab
        # opens; otherwise the first load can race and show an error.
        threading.Timer(0.5, lambda: _open_in_chrome(url)).start()

    try:
        server.serve_forever()
    finally:
        server.server_close()


__all__ = ["build_server", "collect_rows", "serve"]
