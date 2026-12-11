"""Playwright browser session manager supporting CDP attach and persistent login."""

from __future__ import annotations

import os
import subprocess
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TypeVar
from urllib.parse import urlsplit

from playwright.sync_api import Browser, BrowserContext, Page, Playwright, sync_playwright

from app.browser.selectors import (
    COURSE_LINK_SELECTOR,
    LOGGED_IN_HEADER_SELECTOR,
    SIGN_IN_CTA_SELECTOR,
)

_Result = TypeVar("_Result")

_BLOCKED_TRACKER_HOSTS = (
    "google-analytics.com",
    "googletagmanager.com",
    "doubleclick.net",
    "connect.facebook.net",
    "hotjar.com",
    "fullstory.com",
    "intercom.io",
    "cdn.segment.com",
    "api.segment.io",
    "api.amplitude.com",
    "mixpanel.com",
    "clarity.ms",
    "adservice.google.com",
)

_DECORATIVE_IMAGE_HOSTS = (
    "d3njjcbhbojbot.cloudfront.net",
    "images.ctfassets.net",
    "coursera-course-photos.s3.amazonaws.com",
)


def _is_blocked_tracker_url(url: str, resource_type: str = "") -> bool:
    if resource_type == "font":
        return True
    host = (urlsplit(url or "").hostname or "").lower()
    if not host:
        return False
    if any(host == blocked or host.endswith(f".{blocked}") for blocked in _BLOCKED_TRACKER_HOSTS):
        return True
    if resource_type == "image" and any(
        host == img_host or host.endswith(f".{img_host}")
        for img_host in _DECORATIVE_IMAGE_HOSTS
    ):
        return True
    return False

_MUTE_MEDIA_INIT_SCRIPT = """(() => {
    const mute = (element) => {
        if (!(element instanceof HTMLMediaElement)) return;
        element.muted = true;
        element.volume = 0;
    };
    const muteAll = (root) => {
        if (root instanceof HTMLMediaElement) mute(root);
        if (root && typeof root.querySelectorAll === "function") {
            root.querySelectorAll("audio, video").forEach(mute);
        }
    };
    muteAll(document);
    document.addEventListener("play", (event) => mute(event.target), true);
    new MutationObserver((records) => {
        for (const record of records) {
            for (const node of record.addedNodes) muteAll(node);
        }
    }).observe(document, { childList: true, subtree: true });
})();"""


def find_installed_chrome() -> Path | None:
    """Detect installed Google Chrome (or Microsoft Edge Chromium fallback) on Windows."""
    candidates: list[Path] = []
    prog_files = os.environ.get("PROGRAMFILES", r"C:\Program Files")
    prog_files_x86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()

    for base in (prog_files, prog_files_x86):
        if base:
            candidates.append(Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe")
    if local_app_data:
        candidates.append(
            Path(local_app_data) / "Google" / "Chrome" / "Application" / "chrome.exe"
        )
    # Fallback to Microsoft Edge (Chromium-based, supports identical CDP debugging flags)
    for base in (prog_files_x86, prog_files):
        if base:
            candidates.append(Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe")

    for c in candidates:
        if c.exists() and c.is_file():
            return c
    return None


class BrowserSessionManager:
    """Manages either an attached existing browser (CDP) or a persistent Chromium session."""

    def __init__(self, profile_dir: Path) -> None:
        self.profile_dir = Path(profile_dir)
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self._pw: Playwright | None = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None
        self._is_cdp = False
        self._cdp_url: str | None = None
        self._browser_thread_id: int | None = None
        self._tracker_route_installed = False
        self._mute_listener_installed = False
        self._state_lock = threading.Lock()
        self._lock = threading.Lock()
        self._closed = False
        self._browser_executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="coursera-playwright"
        )

    def __enter__(self) -> BrowserSessionManager:
        return self

    def __exit__(self, _exc_type: object, _exc: object, _tb: object) -> None:
        self.close()

    @property
    def is_open(self) -> bool:
        ctx = self._context
        if ctx is None:
            return False
        browser = self._browser
        if browser is not None and hasattr(browser, "is_connected"):
            try:
                if not browser.is_connected():
                    self._reset_session_refs()
                    return False
            except Exception:
                self._reset_session_refs()
                return False
        try:
            pages = getattr(ctx, "pages", None)
            if pages is not None:
                _ = len(pages)
        except Exception:
            self._reset_session_refs()
            return False
        return True

    def _reset_session_refs(self) -> None:
        self._browser = None
        self._context = None
        self._page = None
        self._is_cdp = False
        self._tracker_route_installed = False
        self._mute_listener_installed = False

    def _attach_disconnect_listeners(self) -> None:
        if self._browser is not None and hasattr(self._browser, "on"):
            try:
                self._browser.on("disconnected", lambda *_args: self._reset_session_refs())
            except Exception:
                pass
        if self._context is not None and hasattr(self._context, "on"):
            try:
                self._context.on("close", lambda *_args: self._reset_session_refs())
            except Exception:
                pass

    def run_browser_task(self, callback: Callable[[], _Result]) -> _Result:
        """Run sync Playwright work on one owning thread."""
        if threading.get_ident() == self._browser_thread_id:
            return callback()

        with self._state_lock:
            if self._closed:
                raise RuntimeError("The Coursera browser session is closed.")
            future = self._browser_executor.submit(self._run_browser_callback, callback)
        return future.result()

    def _run_browser_callback(self, callback: Callable[[], _Result]) -> _Result:
        self._browser_thread_id = threading.get_ident()
        return callback()

    def launch_chrome_for_debugging(self, port: int = 9222) -> tuple[bool, str]:
        """
        Launch installed Google Chrome with remote debugging enabled using a
        separate dedicated profile directory (never modifying the user's main profile
        and never closing existing Chrome windows).
        """
        chrome_exe = find_installed_chrome()
        if chrome_exe is None:
            return False, "Google Chrome was not found in standard Windows installation paths."

        debug_profile = self.profile_dir.parent / "chrome_debug_profile"
        debug_profile.mkdir(parents=True, exist_ok=True)
        try:
            subprocess.Popen(
                [
                    str(chrome_exe),
                    f"--remote-debugging-port={port}",
                    f"--user-data-dir={debug_profile}",
                    "--start-maximized",
                    "--mute-audio",
                    "--disable-background-timer-throttling",
                    "--disable-renderer-backgrounding",
                    "--disable-backgrounding-occluded-windows",
                    "https://www.coursera.org/my-learning",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True, f"Launched Google Chrome on port {port} with isolated profile ({debug_profile})."
        except Exception as exc:
            return False, f"Failed to launch Google Chrome: {exc}"

    def connect_existing_browser(self, cdp_url: str = "http://localhost:9222") -> tuple[bool, str]:
        return self.run_browser_task(lambda: self._connect_existing_browser(cdp_url))

    def _connect_existing_browser(self, cdp_url: str) -> tuple[bool, str]:
        """
        Attempt to attach to an already-open Chrome/Edge browser via CDP.
        Returns (success, message).
        """
        with self._lock:
            try:
                if self._context is not None and not self._is_cdp:
                    try:
                        self._context.close()
                    except Exception:
                        pass
                self._reset_session_refs()
                if self._pw is not None:
                    try:
                        self._pw.stop()
                    except Exception:
                        pass
                    self._pw = None
                effective_cdp = cdp_url.replace("://localhost:", "://127.0.0.1:")
                self._pw = sync_playwright().start()
                self._browser = self._pw.chromium.connect_over_cdp(effective_cdp, timeout=15000)
                contexts = self._browser.contexts
                self._context = contexts[0] if contexts else self._browser.new_context(accept_downloads=True)
                pages = list(self._context.pages)
                coursera_page = next(
                    (p for p in pages if "coursera.org" in (getattr(p, "url", "") or "").lower()),
                    None,
                )
                http_page = next(
                    (p for p in pages if (getattr(p, "url", "") or "").lower().startswith(("http://", "https://"))),
                    None,
                )
                self._page = coursera_page or http_page or (pages[0] if pages else self._context.new_page())
                self._is_cdp = True
                self._cdp_url = cdp_url
                self._tracker_route_installed = False
                self._mute_listener_installed = False
                self._attach_disconnect_listeners()
                self._install_media_mute()
                return True, f"Attached to existing browser session ({cdp_url})."
            except Exception as exc:
                if self._pw is not None:
                    try:
                        self._pw.stop()
                    except Exception:
                        pass
                    self._pw = None
                self._reset_session_refs()
                return (
                    False,
                    f"Could not attach to an open browser at {cdp_url}. "
                    "To reuse your current browser, launch Chrome with '--remote-debugging-port=9222', "
                    f"or click 'Connect Coursera' to use the built-in persistent browser. (Details: {exc})",
                )

    def open_browser(self) -> Page:
        """Return active page, or launch persistent Chromium window for one-time manual login."""
        if threading.get_ident() != self._browser_thread_id:
            raise RuntimeError("Call open_browser only inside run_browser_task().")
        with self._lock:
            if self._context is None:
                if self._pw is None:
                    self._pw = sync_playwright().start()
                launch_kwargs: dict[str, object] = {
                    "user_data_dir": str(self.profile_dir),
                    "headless": False,
                    "accept_downloads": True,
                    "no_viewport": True,
                    "args": [
                        "--start-maximized",
                        "--window-size=1280,900",
                        "--mute-audio",
                        "--disable-background-timer-throttling",
                        "--disable-renderer-backgrounding",
                        "--disable-backgrounding-occluded-windows",
                    ],
                }
                installed_browser = find_installed_chrome()
                if installed_browser is not None and installed_browser.name.lower() == "chrome.exe":
                    try:
                        self._context = self._pw.chromium.launch_persistent_context(
                            channel="chrome", **launch_kwargs
                        )
                    except Exception:
                        self._context = self._pw.chromium.launch_persistent_context(**launch_kwargs)
                else:
                    self._context = self._pw.chromium.launch_persistent_context(**launch_kwargs)
                self._page = (
                    self._context.pages[0]
                    if self._context.pages
                    else self._context.new_page()
                )
                self._is_cdp = False
                self._tracker_route_installed = False
                self._mute_listener_installed = False
                self._attach_disconnect_listeners()
                self._install_media_mute()
            elif self._page is None or self._page.is_closed():
                pages = list(self._context.pages)
                coursera_page = next(
                    (p for p in pages if "coursera.org" in (getattr(p, "url", "") or "").lower()),
                    None,
                )
                if self._is_cdp:
                    self._page = coursera_page or self._context.new_page()
                else:
                    self._page = coursera_page or (pages[0] if pages else self._context.new_page())
                self._install_media_mute()
            return self._page  # type: ignore[return-value]

    def _install_media_mute(self) -> None:
        if self._context is None or self._page is None:
            return
        if not self._mute_listener_installed:
            self._context.on("page", self._mute_new_page)
            self._mute_listener_installed = True
        self._mute_new_page(self._page)
        # Do NOT attach wildcard context.route("**/*") on live sessions: in sync Playwright
        # Python, wildcard routing pauses every Chromium network request whenever the sync
        # thread is idle, causing infinite "Loading..." hangs even on fast internet.

    def _install_tracker_blocker(self) -> None:
        """Abort known third-party analytics/ad beacons to speed up Coursera SPA loads."""
        if (
            self._context is None
            or self._tracker_route_installed
            or not hasattr(self._context, "route")
        ):
            return

        def handle_route(route) -> None:
            try:
                req = getattr(route, "request", None)
                req_url = getattr(req, "url", "")
                res_type = str(getattr(req, "resource_type", "") or "").lower()
                if _is_blocked_tracker_url(req_url, res_type):
                    route.abort()
                else:
                    route.continue_()
            except Exception:
                try:
                    route.continue_()
                except Exception:
                    pass

        try:
            self._context.route("**/*", handle_route)
            self._tracker_route_installed = True
        except Exception:
            pass

    @staticmethod
    def _mute_new_page(page: Page) -> None:
        try:
            if page.is_closed():
                return
            if page.url.lower().startswith(("chrome://", "chrome-extension://", "devtools://", "edge://")):
                return
            page.add_init_script(_MUTE_MEDIA_INIT_SCRIPT)
            page.evaluate(_MUTE_MEDIA_INIT_SCRIPT)
        except Exception:
            pass

    def logout(self) -> tuple[bool, str]:
        """Clear session cookies and open the Coursera login page to switch accounts."""
        try:
            return self.run_browser_task(self._logout)
        except Exception as exc:
            return False, f"Could not log out cleanly: {exc}"

    def _logout(self) -> tuple[bool, str]:
        page = self.open_browser()
        cur_url = getattr(page, "url", None)
        if (
            isinstance(cur_url, str)
            and cur_url.startswith(("http://", "https://"))
            and "coursera.org" not in cur_url.lower()
        ):
            try:
                page.goto("https://www.coursera.org/", wait_until="domcontentloaded", timeout=15000)
            except Exception:
                pass
        if self._context is not None:
            try:
                self._context.clear_cookies(domain="coursera.org")
            except TypeError:
                self._context.clear_cookies()
        try:
            page.evaluate(
                """() => {
                    try { localStorage.clear(); } catch (e) {}
                    try { sessionStorage.clear(); } catch (e) {}
                }"""
            )
        except Exception:
            pass
        page.goto("https://www.coursera.org/login", wait_until="domcontentloaded", timeout=30000)
        return True, "Logged out of Coursera; login page opened to switch accounts."

    def wait_for_login(
        self,
        on_status: Callable[[str], None] | None = None,
        timeout_seconds: int = 300,
    ) -> bool:
        return self.run_browser_task(
            lambda: self._wait_for_login(on_status, timeout_seconds)
        )

    def _wait_for_login(
        self,
        on_status: Callable[[str], None] | None,
        timeout_seconds: int,
    ) -> bool:
        """
        Navigate to Coursera My Learning and wait for the user to complete login manually.
        Never requests or stores passwords.
        """
        page = self.open_browser()
        cur_url = (getattr(page, "url", "") or "").lower()
        if not (
            "coursera.org" in cur_url
            and ("/my-learning" in cur_url or "/programs/" in cur_url)
            and "authmode=login" not in cur_url
            and "/login" not in cur_url
        ):
            page.goto("https://www.coursera.org/my-learning", wait_until="domcontentloaded")
        if on_status:
            on_status("Waiting for manual Coursera login in browser...")

        elapsed = 0.0
        while elapsed < timeout_seconds and not self._closed:
            try:
                if hasattr(page, "is_closed") and page.is_closed():
                    return False
                url = page.url.lower()
                parsed = urlsplit(url)
                host = (parsed.hostname or "").lower()
                path = (parsed.path or "").lower()
                is_coursera_host = host == "coursera.org" or host.endswith(".coursera.org")
                if is_coursera_host and "authmode=login" not in url and "/login" not in path:
                    has_sign_in = False
                    try:
                        has_sign_in = page.locator(SIGN_IN_CTA_SELECTOR).count() > 0
                    except Exception:
                        has_sign_in = False
                    logged_in = page.locator(LOGGED_IN_HEADER_SELECTOR).count() > 0
                    has_course_links = page.locator(COURSE_LINK_SELECTOR).count() > 0
                    if (logged_in or has_course_links) and not has_sign_in:
                        if on_status:
                            on_status("Connected to Coursera (authenticated session active).")
                        return True
            except Exception as exc:
                err_low = str(exc).lower()
                if "has been closed" in err_low or "targetclosed" in type(exc).__name__.lower():
                    return False
            try:
                page.wait_for_timeout(1500)
            except Exception:
                return False
            elapsed += 1.5
        return False

    def close(self) -> None:
        if threading.get_ident() == self._browser_thread_id:
            self._close_browser_resources()
            with self._state_lock:
                self._closed = True
            self._browser_executor.shutdown(wait=False)
            return

        with self._state_lock:
            if self._closed:
                return
            self._closed = True
            future = self._browser_executor.submit(
                self._run_browser_callback, self._close_browser_resources
            )
        try:
            future.result(timeout=5.0)
        except Exception:
            pass
        self._browser_executor.shutdown(wait=False)

    def _close_browser_resources(self) -> None:
        with self._lock:
            if self._context is not None and not self._is_cdp:
                try:
                    self._context.close()
                except Exception:
                    pass
            self._context = None
            self._page = None
            self._browser = None
            self._tracker_route_installed = False
            self._mute_listener_installed = False
            if self._pw is not None:
                try:
                    self._pw.stop()
                except Exception:
                    pass
                self._pw = None
