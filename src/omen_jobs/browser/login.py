"""Interactive login.

The one flow in this project that is deliberately manual. A real browser
window opens at the site's login page, the user signs in however they
normally do - Google, LinkedIn SSO, a password manager, a hardware key -
and the resulting session is captured for reuse.

Nothing here automates authentication. That is the point: social sign-in
cannot be driven from a password field, and attempting to would be both
fragile and a terms-of-service problem on every site this targets.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from omen_jobs.browser.driver import BrowserDriver
from omen_jobs.browser.session import SessionStore
from omen_jobs.core.exceptions import BrowserError
from omen_jobs.core.logging import get_logger

log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class LoginTarget:
    """Where to send the user to sign in, and how to tell that it worked.

    Args:
        slug: Site plugin slug.
        login_url: Page the browser opens on.
        success_url_fragment: Substring that appears in the URL once the
            user has landed somewhere authenticated. Used only as a hint
            in the confirmation message, never to gate saving.
    """

    slug: str
    login_url: str
    success_url_fragment: str = ""


# Sites whose sign-in is social/SSO and therefore always manual.
LOGIN_TARGETS: dict[str, LoginTarget] = {
    "linkedin": LoginTarget(
        slug="linkedin",
        login_url="https://www.linkedin.com/login",
        success_url_fragment="/feed",
    ),
    "naukri": LoginTarget(
        slug="naukri",
        login_url="https://www.naukri.com/nlogin/login",
        success_url_fragment="/mnjuser",
    ),
    "indeed": LoginTarget(
        slug="indeed",
        login_url="https://secure.indeed.com/auth",
        success_url_fragment="/myjobs",
    ),
}


async def interactive_login(
    slug: str,
    *,
    driver: BrowserDriver,
    store: SessionStore,
    wait_for_user: Callable[[], None],
) -> bool:
    """Open a browser, let the user sign in, and save the session.

    The browser is forced visible regardless of the configured headless
    setting - a headless interactive login is a contradiction.

    Args:
        slug: Site plugin slug.
        driver: An unstarted browser driver.
        store: Where the resulting session is written.
        wait_for_user: Blocking callback that returns once the user says
            they have finished signing in. The CLI passes a prompt here;
            tests pass a no-op.

    Returns:
        ``True`` if a session was captured and saved.

    Raises:
        BrowserError: If the site has no known login page, or the browser
            could not be driven.
    """
    target = LOGIN_TARGETS.get(slug.strip().lower())
    if target is None:
        known = ", ".join(sorted(LOGIN_TARGETS))
        raise BrowserError(
            f"No interactive login is defined for {slug!r}. Known sites: {known}",
            site=slug,
        )

    await driver.start(headless=False)
    try:
        context = await driver.new_context()
        page = await context.new_page()
        await driver.goto(page, target.login_url)

        log.info("login.awaiting_user", site=target.slug, url=target.login_url)
        # Blocks until the user confirms. Everything that happens in the
        # window in between - MFA, consent screens, a password manager -
        # is entirely theirs.
        wait_for_user()

        landed = page.url
        state = await context.storage_state()
        await context.close()
    finally:
        await driver.close()

    cookies = state.get("cookies", []) if isinstance(state, dict) else []
    if not cookies:
        log.warning("login.no_cookies", site=target.slug, url=landed)
        return False

    store.save(target.slug, dict(state))
    log.info("login.saved", site=target.slug, cookies=len(cookies), url=landed)
    return True


__all__ = ["LOGIN_TARGETS", "LoginTarget", "interactive_login"]
