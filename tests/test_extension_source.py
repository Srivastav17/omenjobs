"""The extension's source is checked here because nothing else checks it.

Twice now a control byte has been written into a JavaScript file by a
tool that formatted a newline into a string literal. Once it killed a
regex silently; once it made the whole content script fail to parse, so
the extension did nothing at all and said nothing about why. Neither was
caught by the Python tests, because neither file is Python.

These are cheap assertions against a failure mode that has already
happened twice.
"""

from __future__ import annotations

import pathlib
import shutil
import subprocess

import pytest

EXTENSION = pathlib.Path(__file__).resolve().parents[1] / "extension"
SCRIPTS = sorted(EXTENSION.glob("*.js"))


def test_scripts_exist() -> None:
    assert SCRIPTS, "no extension scripts found"


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_no_control_bytes(script: pathlib.Path) -> None:
    """A stray control byte parses as whitespace or breaks the file."""
    text = script.read_text(encoding="utf-8")
    stray = {
        (n, hex(ord(c)))
        for n, line in enumerate(text.splitlines(), 1)
        for c in line
        if ord(c) < 0x20 and c != "\t"
    }
    assert not stray, f"{script.name} has control bytes at {sorted(stray)}"


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_parses_as_javascript(script: pathlib.Path) -> None:
    """Ask Node whether the file is valid JavaScript.

    Hand-rolled quote counting was tried first and produced false alarms
    on every URL in the source, because "//" inside a string looks like
    the start of a comment. A real parser has no such trouble, so the
    check is delegated and skipped where Node is absent.
    """
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")

    result = subprocess.run(
        [node, "--check", str(script)], capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, f"{script.name} does not parse: {result.stderr}"


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_balanced_brackets(script: pathlib.Path) -> None:
    text = script.read_text(encoding="utf-8")
    for opener, closer in [("{", "}"), ("(", ")"), ("[", "]")]:
        assert text.count(opener) == text.count(closer), (
            f"{script.name}: unbalanced {opener}{closer}"
        )


def test_never_clicks_submit() -> None:
    """The one rule the extension must not break.

    Submitting is the user's decision. If a future edit ever adds a click
    on a submit control, this fails.
    """
    content = (EXTENSION / "content.js").read_text(encoding="utf-8")
    assert "ACTION_TYPES" in content, "the submit-control guard is gone"
    for banned in ["submit()", '[type=submit]"', "requestSubmit"]:
        assert banned not in content, f"content.js may submit the form: {banned}"


def test_no_control_bytes_in_python_source() -> None:
    """The same corruption has hit Python source, not just JavaScript.

    A word-boundary escape in a regex was written into the file as a
    literal backspace byte four separate times. In a regex it matches
    nothing and raises nothing, so the guard it belonged to was simply
    dead - which is the worst way for a check to fail.
    """
    root = pathlib.Path(__file__).resolve().parents[1] / "src"
    offenders = [
        f"{path.relative_to(root)}:{n}"
        for path in root.rglob("*.py")
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if any(ord(c) < 0x20 and c != chr(9) for c in line)
    ]
    assert not offenders, f"control bytes in Python source: {offenders}"
