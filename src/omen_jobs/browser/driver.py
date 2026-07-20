"""Playwright driver.

A thin, opinionated wrapper around Playwright that owns the parts every
site plugin would otherwise reimplement: launching, replaying a saved
session, retrying transient navigation failures, capturing a screenshot
when something goes wrong, and recognising the handful of page states that
mean "a human needs to look at this".

Everything here is async because Playwright's async API is what supports
concurrent contexts cleanly. Plugins that only need HTTP never touch this
module at all.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import TracebackType
from typing import TYPE_CHECKING, Any, Self

from omen_jobs.core.clock import utcnow
from omen_jobs.core.exceptions import (
    BrowserError,
    InterventionReason,
    InterventionRequired,
)
from omen_jobs.core.logging import get_logger

if TYPE_CHECKING:  # pragma: no cover - import cost only matters at runtime
    from playwright.async_api import Browser, BrowserContext, Page

log = get_logger(__name__)

# Substrings that, when present in page text, mean automation should stop
# and hand control back. Deliberately conservative: a false positive costs
# one manual glance, a false negative costs a silently wrong scrape.
_CAPTCHA_MARKERS = (
    "captcha",
    "are you a robot",
    "verify you are human",
    "unusual traffic",
    "security check",
)
_LOGIN_MARKERS = (
    "sign in",
    "log in to continue",
    "please log in",
    "session expired",
)


class BrowserDriver:
    """Owns a Playwright browser and the contexts opened from it.

    Args:
        engine: ``chromium``, ``firefox``, or ``webkit``.
        headless: Whether to run without a visible window. Interactive
            login always forces this off, whatever the configured value.
        slow_mo_ms: Artificial delay between operations, for debugging.
        default_timeout_ms: Default timeout for element operations.
        navigation_timeout_ms: Default timeout for page navigation.
        screenshots_dir: Where failure screenshots are written.
        screenshot_on_error: Whether to capture on failure at all.
        max_retries: Attempts for operations that are retried.
        retry_backoff_seconds: Base delay for exponential backoff.
    """

    def __init__(
        self,
        *,
        engine: str = "chromium",
        headless: bool = False,
        slow_mo_ms: int = 0,
        default_timeout_ms: int = 30_000,
        navigation_timeout_ms: int = 60_000,
        screenshots_dir: Path | None = None,
        screenshot_on_error: bool = True,
        max_retries: int = 3,
        retry_backoff_seconds: float = 2.0,
    ) -> None:
        self._engine = engine
        self._headless = headless
        self._slow_mo_ms = slow_mo_ms
        self._default_timeout_ms = default_timeout_ms
        self._navigation_timeout_ms = navigation_timeout_ms
        self._screenshots_dir = screenshots_dir
        self._screenshot_on_error = screenshot_on_error
        self._max_retries = max_retries
        self._retry_backoff = retry_backoff_seconds

        self._playwright: Any = None
        self._browser: Browser | None = None

    @classmethod
    def from_settings(cls, settings: Any, screenshots_dir: Path) -> BrowserDriver:
        """Build a driver from :class:`BrowserSettings`.

        Args:
            settings: The ``browser`` section of application settings.
            screenshots_dir: Where to write failure screenshots.

        Returns:
            A configured, unstarted :class:`BrowserDriver`.
        """
        return cls(
            engine=settings.engine,
            headless=settings.headless,
            slow_mo_ms=settings.slow_mo_ms,
            default_timeout_ms=settings.default_timeout_ms,
            navigation_timeout_ms=settings.navigation_timeout_ms,
            screenshots_dir=screenshots_dir,
            screenshot_on_error=settings.screenshot_on_error,
            max_retries=settings.max_retries,
            retry_backoff_seconds=settings.retry_backoff_seconds,
        )

    async def start(self, *, headless: bool | None = None) -> None:
        """Launch the browser.

        Args:
            headless: Overrides the configured mode for this launch.

        Raises:
            BrowserError: If Playwright is not installed or the browser
                binary is missing.
        """
        if self._browser is not None:
            return
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:  # pragma: no cover - dependency is declared
            raise BrowserError(
                "Playwright is not installed. Run: pip install -e '.[dev]'"
            ) from exc

        self._playwright = await async_playwright().start()
        launcher = getattr(self._playwright, self._engine)
        try:
            self._browser = await launcher.launch(
                headless=self._headless if headless is None else headless,
                slow_mo=self._slow_mo_ms or None,
            )
        except Exception as exc:
            await self._shutdown_playwright()
            raise BrowserError(
                "Could not launch the browser. If this is a fresh install, run: "
                "python -m playwright install chromium",
                engine=self._engine,
                detail=str(exc),
            ) from exc
        log.debug("browser.started", engine=self._engine)

    async def new_context(
        self,
        *,
        storage_state: dict[str, Any] | None = None,
        user_agent: str | None = None,
    ) -> BrowserContext:
        """Open an isolated browser context.

        Args:
            storage_state: A previously saved Playwright storage state,
                which is what makes a social login survive between runs.
            user_agent: Override the default user agent.

        Returns:
            A new :class:`BrowserContext` with timeouts applied.

        Raises:
            BrowserError: If the browser has not been started.
        """
        if self._browser is None:
            raise BrowserError("Browser is not started; call start() first")
        context = await self._browser.new_context(
            storage_state=storage_state,  # type: ignore[arg-type]
            user_agent=user_agent,
        )
        context.set_default_timeout(self._default_timeout_ms)
        context.set_default_navigation_timeout(self._navigation_timeout_ms)
        return context

    async def goto(self, page: Page, url: str, *, wait_until: str = "domcontentloaded") -> None:
        """Navigate, retrying transient failures with exponential backoff.

        Args:
            page: The page to navigate.
            url: Destination URL.
            wait_until: Playwright load state to wait for.

        Raises:
            BrowserError: If every attempt fails.
        """
        last_error: Exception | None = None
        for attempt in range(1, self._max_retries + 1):
            try:
                await page.goto(url, wait_until=wait_until)  # type: ignore[arg-type]
                return
            except Exception as exc:
                last_error = exc
                log.warning(
                    "browser.goto_failed",
                    url=url,
                    attempt=attempt,
                    max_attempts=self._max_retries,
                    error=str(exc),
                )
                if attempt < self._max_retries:
                    await asyncio.sleep(self._retry_backoff * (2 ** (attempt - 1)))

        await self.capture_failure(page, "navigation")
        raise BrowserError(
            "Navigation failed after every retry",
            url=url,
            attempts=self._max_retries,
            detail=str(last_error),
        ) from last_error

    async def guard_page(self, page: Page, *, site: str) -> None:
        """Stop the run if the page needs a human.

        Checks for the page states automation must not push through: a
        CAPTCHA, or a login wall where a saved session was expected to
        already be in effect.

        Args:
            page: The page to inspect.
            site: Site slug, for the error context.

        Raises:
            InterventionRequired: If the page needs the user.
        """
        try:
            body = (await page.inner_text("body")).lower()
        except Exception:
            # A page that cannot be read is handled by the caller's own
            # error path; there is nothing to assert about it here.
            return

        title = (await page.title()).lower()
        haystack = f"{title}\n{body[:4000]}"

        if any(marker in haystack for marker in _CAPTCHA_MARKERS):
            shot = await self.capture_failure(page, f"{site}-captcha")
            raise InterventionRequired(
                f"{site} presented a CAPTCHA or bot check. Solve it in the open "
                "browser window, then run the command again.",
                reason=InterventionReason.CAPTCHA,
                site=site,
                url=page.url,
                screenshot=str(shot) if shot else None,
            )

        if any(marker in haystack for marker in _LOGIN_MARKERS):
            shot = await self.capture_failure(page, f"{site}-login")
            raise InterventionRequired(
                f"{site} is asking for a login, so the saved session has "
                f"expired. Run: omen auth login {site}",
                reason=InterventionReason.LOGIN_REQUIRED,
                site=site,
                url=page.url,
                screenshot=str(shot) if shot else None,
            )

    async def capture_failure(self, page: Page, label: str) -> Path | None:
        """Screenshot a page for post-mortem inspection.

        Never raises: a failed screenshot must not mask the error that
        prompted it.

        Args:
            page: The page to capture.
            label: Slug included in the filename.

        Returns:
            The path written, or ``None`` if capture was off or failed.
        """
        if not self._screenshot_on_error or self._screenshots_dir is None:
            return None
        stamp = utcnow().strftime("%Y%m%dT%H%M%SZ")
        safe = "".join(c if c.isalnum() or c in "-_" else "-" for c in label)
        target = self._screenshots_dir / f"{stamp}-{safe}.png"
        try:
            self._screenshots_dir.mkdir(parents=True, exist_ok=True)
            await page.screenshot(path=str(target), full_page=True)
        except Exception as exc:
            log.warning("browser.screenshot_failed", label=label, error=str(exc))
            return None
        log.info("browser.screenshot", path=str(target))
        return target

    async def close(self) -> None:
        """Close the browser and release Playwright."""
        if self._browser is not None:
            try:
                await self._browser.close()
            except Exception as exc:  # pragma: no cover - best-effort teardown
                log.warning("browser.close_failed", error=str(exc))
            self._browser = None
        await self._shutdown_playwright()
        log.debug("browser.closed")

    async def _shutdown_playwright(self) -> None:
        """Stop the Playwright process, tolerating an already-dead one."""
        if self._playwright is None:
            return
        try:
            await self._playwright.stop()
        except Exception as exc:  # pragma: no cover - best-effort teardown
            log.warning("browser.playwright_stop_failed", error=str(exc))
        self._playwright = None

    async def __aenter__(self) -> Self:
        """Start the browser on context entry."""
        await self.start()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Close the browser on context exit."""
        await self.close()


__all__ = ["BrowserDriver"]
