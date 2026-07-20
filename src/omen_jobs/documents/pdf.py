"""PDF rendering.

Reproduces the layout of the candidate's own resume template: a centred
serif name block, a contact line beneath it, section headings ruled with
a full-width line, and role entries with the employer on the left and
dates flush right.

Everything stays a single column of real text. Applicant tracking systems
extract a text layer, and the things that make a resume look designed -
columns, text boxes, tables, graphics - are exactly what turn that
extraction into garbage. Right-aligned dates are done by measuring string
width and positioning, not with a table, so the text layer stays linear
and readable in document order.
"""

from __future__ import annotations

import re
from pathlib import Path

from omen_jobs.core.exceptions import OmenError
from omen_jobs.core.logging import get_logger

log = get_logger(__name__)

# Layout constants, in millimetres, matched to the source template.
_MARGIN_X = 16.0
_MARGIN_TOP = 15.0
_MARGIN_BOTTOM = 15.0

# Core PDF fonts have no glyph for these, and a missing glyph renders as
# nothing at all - a silent hole in the text. Substitution beats loss.
# "·" (U+00B7) is deliberately absent: it exists in latin-1 and is the
# bullet and separator the source template uses, so substituting it would
# replace the very glyph we want.
_SUBSTITUTIONS = {
    "‘": "'", "’": "'", "“": '"', "”": '"',
    "–": "-", "—": "-", "−": "-", " ": " ",
    "•": "·", "…": "...", "→": "->",
    "≥": ">=", "≤": "<=", "₹": "Rs ", "€": "EUR ",
    "£": "GBP ", "™": "(TM)", "®": "(R)",
}


def _latin1_safe(text: str) -> str:
    """Make text renderable by the core PDF fonts.

    Args:
        text: Arbitrary text, possibly containing typographic characters.

    Returns:
        Text encodable as latin-1, with sensible substitutions.
    """
    for source, target in _SUBSTITUTIONS.items():
        text = text.replace(source, target)
    return text.encode("latin-1", "ignore").decode("latin-1")


_MARKUP = re.compile(r"\*\*(.+?)\*\*|__(.+?)__|\*(.+?)\*|`(.+?)`")


def _strip_markup(text: str) -> str:
    """Remove inline markdown emphasis, keeping the text itself."""
    return _MARKUP.sub(lambda m: next(g for g in m.groups() if g is not None), text)


def render_markdown(markdown: str, destination: Path) -> Path:
    """Render a markdown resume to a PDF matching the resume template.

    Understands the subset this project generates: ``#`` name, ``##``
    section, ``###`` role title, ``**Employer** | dates`` meta lines,
    ``-`` bullets, and plain paragraphs.

    Args:
        markdown: The resume as markdown.
        destination: Where to write the PDF.

    Returns:
        The path written.

    Raises:
        OmenError: If fpdf2 is missing or the file cannot be written.
    """
    try:
        from fpdf import FPDF
    except ImportError as exc:  # pragma: no cover - dependency is declared
        raise OmenError(
            "PDF support needs fpdf2. Run: pip install -e '.[dev]'"
        ) from exc

    pdf = FPDF(format="A4", unit="mm")
    pdf.set_auto_page_break(auto=True, margin=_MARGIN_BOTTOM)
    pdf.set_margins(left=_MARGIN_X, top=_MARGIN_TOP, right=_MARGIN_X)
    pdf.add_page()
    content_width = pdf.w - (2 * _MARGIN_X)

    # Ink colour: near-black for body, the template's slate blue for the
    # name and section headings.
    body_rgb = (26, 26, 26)
    heading_rgb = (31, 56, 78)

    # fpdf2's cell() leaves the cursor to the RIGHT of what it drew. Every
    # branch below therefore resets x to the margin first and ends with
    # the cursor on a fresh line, or each line inherits the previous
    # line's horizontal offset and the layout walks off the page.
    for raw_line in markdown.splitlines():
        line = _latin1_safe(raw_line.rstrip())

        if not line.strip():
            continue

        pdf.set_x(_MARGIN_X)

        # --- Name: centred, large serif -------------------------------
        if line.startswith("# "):
            pdf.set_font("Times", "B", 25)
            pdf.set_text_color(*heading_rgb)
            pdf.cell(
                content_width,
                11,
                _strip_markup(line[2:].strip()),
                align="C",
                new_x="LMARGIN",
                new_y="NEXT",
            )

        # --- Section heading: hairline above, solid rule below --------
        elif line.startswith("## "):
            pdf.ln(3.4)
            # The template brackets each section: a light hairline above
            # the heading and a solid rule beneath it.
            y_top = pdf.get_y()
            pdf.set_draw_color(200, 203, 208)
            pdf.set_line_width(0.2)
            pdf.line(_MARGIN_X, y_top, pdf.w - _MARGIN_X, y_top)
            pdf.ln(1.8)

            pdf.set_x(_MARGIN_X)
            pdf.set_font("Times", "B", 12.5)
            pdf.set_text_color(*heading_rgb)
            pdf.cell(
                content_width,
                6,
                _strip_markup(line[3:].strip()).upper(),
                new_x="LMARGIN",
                new_y="NEXT",
            )
            y = pdf.get_y() + 0.2
            pdf.set_draw_color(*heading_rgb)
            pdf.set_line_width(0.45)
            pdf.line(_MARGIN_X, y, pdf.w - _MARGIN_X, y)
            pdf.ln(2.6)

        # --- Role title: bold serif -----------------------------------
        elif line.startswith("### "):
            pdf.ln(1.8)
            pdf.set_x(_MARGIN_X)
            pdf.set_font("Times", "B", 11.5)
            pdf.set_text_color(*heading_rgb)
            pdf.multi_cell(
                content_width,
                5.2,
                _strip_markup(line[4:].strip()),
                new_x="LMARGIN",
                new_y="NEXT",
            )

        # --- Bullets: hanging indent, middot marker -------------------
        elif line.startswith("- "):
            content = line[2:].strip()
            title, detail = _split_titled_entry(content)

            if title is not None:
                # An entry like "**PGPPro** - Indian School of Business"
                # is a credential, not a prose bullet. The template sets
                # those as a bold name with its details beneath, no
                # marker, which is how education and certifications read.
                pdf.ln(1.2)
                pdf.set_x(_MARGIN_X)
                pdf.set_font("Times", "B", 10.5)
                pdf.set_text_color(*body_rgb)
                pdf.multi_cell(content_width, 5.0, title, new_x="LMARGIN", new_y="NEXT")
                if detail:
                    pdf.set_x(_MARGIN_X)
                    pdf.set_font("Times", "", 9.5)
                    pdf.multi_cell(
                        content_width, 4.6, detail, new_x="LMARGIN", new_y="NEXT"
                    )
            else:
                pdf.set_font("Times", "", 10)
                pdf.set_text_color(*body_rgb)
                pdf.cell(3.4, 4.8, "·", new_x="RIGHT", new_y="TOP")
                pdf.multi_cell(
                    content_width - 3.4,
                    4.8,
                    _strip_markup(content),
                    new_x="LMARGIN",
                    new_y="NEXT",
                )

        # --- Employer + dates, or plain paragraph ---------------------
        else:
            employer, dates = _split_meta(line)
            if employer is not None:
                # Employer left, dates flush right, sharing one baseline.
                # Two cells rather than a table, so the extracted text
                # layer stays linear and in reading order.
                half = content_width / 2
                pdf.set_text_color(*body_rgb)
                pdf.set_font("Times", "B", 10)
                pdf.cell(half, 5.0, employer, new_x="RIGHT", new_y="TOP")
                # Dates are bold in the template too, just a shade smaller.
                pdf.set_font("Times", "B", 9.5)
                pdf.cell(half, 5.0, dates, align="R", new_x="LMARGIN", new_y="NEXT")
            else:
                bold = line.strip().startswith("**")
                pdf.set_font("Times", "B" if bold else "", 10)
                pdf.set_text_color(*body_rgb)
                pdf.multi_cell(
                    content_width,
                    4.9,
                    _strip_markup(line),
                    align="C" if _is_contact_line(line) else "L",
                    new_x="LMARGIN",
                    new_y="NEXT",
                )

    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        pdf.output(str(destination))
    except OSError as exc:
        raise OmenError(
            "Could not write the PDF", path=str(destination), detail=str(exc)
        ) from exc

    log.info("pdf.written", path=str(destination), bytes=destination.stat().st_size)
    return destination


def _is_contact_line(line: str) -> bool:
    """Whether a paragraph is the contact header under the name.

    Detected by content rather than position so a resume without an email
    still renders sensibly instead of centring its first paragraph.
    """
    return "@" in line and ("·" in line or "|" in line)


def _split_titled_entry(content: str) -> tuple[str | None, str]:
    """Split a credential bullet into its bold name and its details.

    Education and certification entries are written ``**PGPPro** -
    Indian School of Business · July 2021``. The template renders those
    as a bold name with its details on the line beneath, rather than as a
    prose bullet, so they need separating.

    Args:
        content: The bullet text, without its leading marker.

    Returns:
        ``(title, detail)``, or ``(None, "")`` for an ordinary bullet.
    """
    if not content.startswith("**"):
        return None, ""
    match = re.match(r"\*\*(?P<title>.+?)\*\*\s*[-–—·|]?\s*(?P<detail>.*)$", content)
    if not match:
        return None, ""
    return match.group("title").strip(), match.group("detail").strip()


def _split_meta(line: str) -> tuple[str | None, str]:
    """Split an employer/dates meta line into its two halves.

    Matches ``**Employer** | dates`` - the form :meth:`TailoredResume.
    to_markdown` emits - so the employer can be set left and the dates
    flush right.

    Args:
        line: A candidate markdown line.

    Returns:
        ``(employer, dates)``, or ``(None, "")`` if this is not a meta
        line.
    """
    if not line.strip().startswith("**"):
        return None, ""
    match = re.match(r"\*\*(?P<employer>.+?)\*\*\s*[|·-]?\s*(?P<dates>.*)$", line.strip())
    if not match:
        return None, ""
    dates = match.group("dates").strip()
    if not dates:
        return None, ""
    return match.group("employer").strip(), dates


__all__ = ["render_markdown"]
