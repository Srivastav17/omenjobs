"""Tests for persisted browser sessions and the interactive login flow.

No test launches a real browser. The login flow is exercised through fake
Playwright objects, because what matters here is the contract - a session
is only saved when sign-in actually produced cookies - not Playwright's
own behaviour.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from omen_jobs.browser.login import LOGIN_TARGETS, interactive_login
from omen_jobs.browser.session import SessionStore
from omen_jobs.core.clock import utcnow
from omen_jobs.core.exceptions import BrowserError

SAMPLE_STATE: dict[str, Any] = {
    "cookies": [{"name": "li_at", "value": "secret", "domain": ".linkedin.com"}],
    "origins": [],
}


@pytest.fixture
def store(tmp_path: Path) -> SessionStore:
    """A session store rooted in a temporary directory."""
    return SessionStore(tmp_path / "sessions")


# --- Session storage ------------------------------------------------------


def test_saving_then_loading_round_trips(store: SessionStore) -> None:
    """State written for a site comes back unchanged."""
    store.save("linkedin", SAMPLE_STATE)
    assert store.load("linkedin") == SAMPLE_STATE
    assert store.exists("linkedin")


def test_loading_an_absent_session_returns_none(store: SessionStore) -> None:
    """A site never logged into has no session, and that is not an error."""
    assert store.load("naukri") is None
    assert not store.exists("naukri")


def test_a_corrupt_session_is_treated_as_absent(store: SessionStore) -> None:
    """Unreadable state degrades to "log in again", not a crash.

    The recovery is identical either way, so raising would only turn a
    recoverable state into a failed run.
    """
    store.save("linkedin", SAMPLE_STATE)
    store.path_for("linkedin").write_text("{ not json", encoding="utf-8")
    assert store.load("linkedin") is None


def test_a_session_missing_its_state_key_is_absent(store: SessionStore) -> None:
    """A structurally wrong file is rejected rather than half-read."""
    path = store.path_for("linkedin")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"site": "linkedin"}), encoding="utf-8")
    assert store.load("linkedin") is None


def test_site_names_are_normalised(store: SessionStore) -> None:
    """Casing in a slug never produces a second session file."""
    store.save("LinkedIn", SAMPLE_STATE)
    assert store.load("linkedin") == SAMPLE_STATE
    assert store.list_sites() == ["linkedin"]


def test_a_fresh_session_is_not_stale(store: SessionStore) -> None:
    """A session saved just now is usable."""
    store.save("linkedin", SAMPLE_STATE)
    assert not store.is_stale("linkedin")


def test_an_old_session_is_stale(store: SessionStore) -> None:
    """Age past the window means log in again."""
    store.save("linkedin", SAMPLE_STATE)
    path = store.path_for("linkedin")
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["saved_at"] = (utcnow() - timedelta(days=90)).isoformat()
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert store.is_stale("linkedin")


def test_an_absent_session_counts_as_stale(store: SessionStore) -> None:
    """Nothing stored means the user must log in, which is the same answer."""
    assert store.is_stale("linkedin")


def test_an_undateable_session_counts_as_stale(store: SessionStore) -> None:
    """A session with no readable timestamp is not trusted.

    The cheap failure is one unnecessary login; the expensive one is a run
    that silently scrapes logged-out pages.
    """
    path = store.path_for("linkedin")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"state": SAMPLE_STATE}), encoding="utf-8")
    assert store.is_stale("linkedin")


def test_deleting_reports_whether_anything_was_removed(store: SessionStore) -> None:
    """Delete is honest about whether it did something."""
    store.save("linkedin", SAMPLE_STATE)
    assert store.delete("linkedin") is True
    assert store.delete("linkedin") is False


def test_listing_sites_is_empty_before_any_login(store: SessionStore) -> None:
    """A store with no directory yet lists nothing rather than raising."""
    assert store.list_sites() == []


# --- Interactive login ----------------------------------------------------


class FakePage:
    """A page that records navigation and reports a landing URL."""

    def __init__(self, url: str = "https://www.linkedin.com/feed") -> None:
        self.url = url
        self.visited: list[str] = []

    async def goto(self, url: str, **_: Any) -> None:
        self.visited.append(url)


class FakeContext:
    """A context returning a canned storage state."""

    def __init__(self, state: dict[str, Any], page: FakePage) -> None:
        self._state = state
        self._page = page
        self.closed = False

    async def new_page(self) -> FakePage:
        return self._page

    async def storage_state(self) -> dict[str, Any]:
        return self._state

    async def close(self) -> None:
        self.closed = True


class FakeDriver:
    """A driver that hands out a fake context and records its lifecycle."""

    def __init__(self, state: dict[str, Any]) -> None:
        self.page = FakePage()
        self.context = FakeContext(state, self.page)
        self.started_headless: bool | None = None
        self.closed = False

    async def start(self, *, headless: bool | None = None) -> None:
        self.started_headless = headless

    async def new_context(self, **_: Any) -> FakeContext:
        return self.context

    async def goto(self, page: FakePage, url: str, **_: Any) -> None:
        await page.goto(url)

    async def close(self) -> None:
        self.closed = True


async def test_login_saves_the_session_and_opens_the_login_page(
    store: SessionStore,
) -> None:
    """A completed sign-in is captured and stored."""
    driver = FakeDriver(SAMPLE_STATE)
    prompted = False

    def wait_for_user() -> None:
        nonlocal prompted
        prompted = True

    saved = await interactive_login(
        "linkedin", driver=driver, store=store, wait_for_user=wait_for_user
    )

    assert saved is True
    assert prompted, "the user must be given a chance to sign in"
    assert driver.page.visited == [LOGIN_TARGETS["linkedin"].login_url]
    assert store.load("linkedin") == SAMPLE_STATE


async def test_login_forces_a_visible_browser(store: SessionStore) -> None:
    """Headless interactive login is a contradiction and is overridden."""
    driver = FakeDriver(SAMPLE_STATE)
    await interactive_login(
        "linkedin", driver=driver, store=store, wait_for_user=lambda: None
    )
    assert driver.started_headless is False


async def test_login_without_cookies_saves_nothing(store: SessionStore) -> None:
    """An abandoned sign-in must not leave a useless session behind.

    Saving here would be worse than saving nothing: later runs would find
    a session file, trust it, and scrape logged-out pages.
    """
    driver = FakeDriver({"cookies": [], "origins": []})
    saved = await interactive_login(
        "linkedin", driver=driver, store=store, wait_for_user=lambda: None
    )
    assert saved is False
    assert not store.exists("linkedin")


async def test_login_always_closes_the_browser(store: SessionStore) -> None:
    """The browser is released even though the flow blocks on the user."""
    driver = FakeDriver(SAMPLE_STATE)
    await interactive_login(
        "linkedin", driver=driver, store=store, wait_for_user=lambda: None
    )
    assert driver.closed


async def test_login_to_an_unknown_site_is_rejected(store: SessionStore) -> None:
    """A site with no login flow names the ones that have one."""
    driver = FakeDriver(SAMPLE_STATE)
    with pytest.raises(BrowserError) as exc_info:
        await interactive_login(
            "monster", driver=driver, store=store, wait_for_user=lambda: None
        )
    assert "linkedin" in str(exc_info.value)


def test_every_login_target_has_a_real_url() -> None:
    """Each configured target points somewhere fetchable."""
    for slug, target in LOGIN_TARGETS.items():
        assert target.slug == slug
        assert target.login_url.startswith("https://")
