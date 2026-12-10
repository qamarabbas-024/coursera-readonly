"""Official Coursera Files/Downloads panel video download & quality selection."""

from __future__ import annotations

import hashlib
import re
import shutil
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Download, Locator, Page
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from app.browser.course_discovery import DiscoveredCourse, DiscoveredLesson
from app.browser.selectors import (
    DOWNLOADS_OR_FILES_TAB_SELECTOR,
    FILES_PANEL_SELECTORS,
    GENERIC_BUTTON_SELECTOR,
    LECTURE_TAB_BAR_READY_SELECTOR,
    LECTURE_VIDEO_LINK_WAIT_SELECTOR,
    OFFICIAL_DOWNLOAD_FAST_LINKS_SELECTOR,
    VIDEO_SELECTOR,
)
from app.database import sanitize_filename
from app.ffprobe_checker import VideoProbeResult

MAX_PENDING_OFFICIAL_DOWNLOADS = 10

_QUALITY_HEIGHTS = {
    "2160p": 2160,
    "1440p": 1440,
    "1080p": 1080,
    "720p": 720,
    "480p": 480,
    "360p": 360,
    "240p": 240,
}


@dataclass
class _VideoDownloadOption:
    locator: Locator
    height: int | None


@dataclass
class OfficialDownloadResult:
    files: list[Path]
    message: str
    video_probe: VideoProbeResult | None = None
    fatal: bool = False
    pending_download: _PendingOfficialDownload | None = None
    retryable: bool = True
    tab_bar_hydrated: bool = True


@dataclass
class _PendingOfficialDownload:
    download: Download
    video_path: Path
    title: str
    lesson_url: str
    page: Page
    attempt: int
    player_page: Page | None = None
    extra_pages: tuple[Page, ...] = ()


@dataclass
class _QueuedVideoImport:
    download: _PendingOfficialDownload
    course_folder: str
    module_id: int
    module_folder: str
    lesson: DiscoveredLesson
    retry_after_finish_failure: bool = True
    duplicate_handling: str | None = None
    course: DiscoveredCourse | None = None
    module_name: str = ""


def _quality_height(label: str) -> int | None:
    match = re.search(r"(?<!\d)(2160|1440|1080|720|480|360|240)\s*p\b", label, re.IGNORECASE)
    if match:
        return int(match.group(1))
    if re.search(r"\b4k\b", label, re.IGNORECASE):
        return 2160
    return None


def _is_video_download(label: str) -> bool:
    lowered = label.lower()
    if any(
        term in lowered
        for term in (
            ".vtt",
            ".srt",
            ".txt",
            ".pdf",
            ".doc",
            ".ppt",
            ".csv",
            ".zip",
            ".xlsx",
            "subtitle",
            "caption",
            "transcript",
        )
    ):
        return False
    return (
        ".mp4" in lowered
        or re.search(r"\bvideo\b", lowered) is not None
        or _quality_height(lowered) is not None
    )


def _choose_video_download(
    options: list[_VideoDownloadOption], preferred_quality: str
) -> _VideoDownloadOption | None:
    """Choose from official UI options without probing hidden media sources."""
    if not options:
        return None

    labeled = [option for option in options if option.height is not None]
    if not labeled:
        return options[0]

    preferred = preferred_quality.strip().lower()
    if preferred in {"max", "highest", "highest available"}:
        return max(labeled, key=lambda option: option.height or 0)
    target_height = _QUALITY_HEIGHTS.get(preferred)
    if target_height is None:
        return max(labeled, key=lambda option: option.height or 0)

    exact = next((option for option in labeled if option.height == target_height), None)
    if exact:
        return exact

    below_target = [option for option in labeled if (option.height or 0) <= target_height]
    if below_target:
        return max(below_target, key=lambda option: option.height or 0)
    return min(labeled, key=lambda option: option.height or 0)


class OfficialDownloadMixin:
    """Mixin handling visible official Files/Downloads panel video downloads."""

    @staticmethod
    def _is_allowed_download_tab_url(url: str) -> bool:
        low = (url or "").strip().lower()
        if not low or low == "about:blank" or low.startswith("blob:"):
            return True
        if ".mp4" in low:
            return True
        host = (urlsplit(low).hostname or "").lower()
        return (
            host == "coursera.org"
            or host.endswith(".coursera.org")
            or "cloudfront.net" in host
            or "amazonaws.com" in host
            or "akamai" in host
            or "coursera" in host
        )

    def _download_official_lesson(
        self, page: Page, lesson_url: str, title: str, _attempt: int = 0
    ) -> OfficialDownloadResult:
        started = self._start_official_lesson_download(
            page, lesson_url, title, _attempt=_attempt
        )
        if started.pending_download is None:
            return started
        return self._complete_official_lesson_download(started.pending_download)

    def _start_official_lesson_download(
        self, page: Page, lesson_url: str, title: str, _attempt: int = 0
    ) -> OfficialDownloadResult:
        """
        Navigate to lesson page and use its visible official Files/Downloads panel.
        Start the visible official download without waiting for the file to finish.
        """
        try:
            self._navigate_to_lesson(page, lesson_url, goto_timeout=20000)
            self._mute_page_audio(page)
        except PlaywrightTimeoutError:
            return OfficialDownloadResult(
                [],
                "Coursera lesson navigation timed out after 20 seconds; check the browser and connection.",
                fatal=True,
            )
        except Exception:
            try:
                page_closed = page.is_closed()
            except Exception:
                page_closed = False
            if page_closed:
                return OfficialDownloadResult(
                    [],
                    "The Coursera browser page closed while opening this lesson; reconnect the browser and retry.",
                    fatal=True,
                )
            return OfficialDownloadResult(
                [],
                "Could not open the lesson page; check login, connection, and browser status.",
            )
        try:
            page.wait_for_function(
                """() => {
                    const text = document.body?.innerText?.trim() || "";
                    return text.length > 10 && text !== "Loading...";
                }""",
                timeout=35000,
            )
        except PlaywrightTimeoutError:
            try:
                page.reload(wait_until="domcontentloaded", timeout=45000)
                page.wait_for_function(
                    """() => {
                        const text = document.body?.innerText?.trim() || "";
                        return text.length > 10 && text !== "Loading...";
                    }""",
                    timeout=25000,
                )
            except Exception:
                return OfficialDownloadResult(
                    [],
                    "Coursera's lesson page remained on its loading screen; will retry later.",
                    fatal=False,
                )
        # Wait for the lecture tab bar (Files/Downloads/Transcript/Notes) to hydrate before
        # concluding a lesson has no official download, preventing slow-Wi-Fi false skips.
        tab_bar_hydrated = False
        try:
            page.locator(LECTURE_TAB_BAR_READY_SELECTOR).first.wait_for(
                state="visible", timeout=12000
            )
            tab_bar_hydrated = True
        except Exception:
            pass
        file_panel: Locator | None = None
        panel_name = ""
        try:
            candidate = page.locator(DOWNLOADS_OR_FILES_TAB_SELECTOR).first
            candidate.wait_for(state="visible", timeout=10000)
            file_panel = candidate
            tab_bar_hydrated = True
            label = ""
            try:
                label = (
                    candidate.inner_text()
                    or candidate.get_attribute("aria-label")
                    or candidate.get_attribute("title")
                    or ""
                ).strip()
            except Exception:
                pass
            panel_name = "Downloads" if "download" in label.lower() else "Files"
        except Exception:
            file_panel = None
        if file_panel is None:
            for name, selector, timeout_ms in FILES_PANEL_SELECTORS:
                try:
                    candidate = page.locator(selector).first
                    candidate.wait_for(state="visible", timeout=timeout_ms)
                    file_panel = candidate
                    panel_name = name
                    tab_bar_hydrated = True
                    break
                except Exception:
                    continue
        if file_panel is None:
            return OfficialDownloadResult(
                [],
                "Coursera did not show a visible Files or Downloads panel for this lesson. "
                "It may not offer an official browser download here.",
                tab_bar_hydrated=tab_bar_hydrated,
            )

        panel_is_open = any(
            file_panel.get_attribute(attribute) in {"true", "on", "active", "open"}
            for attribute in ("aria-pressed", "aria-selected", "aria-expanded", "data-state")
        )
        if not panel_is_open:
            self._dismiss_blocking_modal(page)
            try:
                file_panel.click(timeout=2500)
            except Exception as exc:
                self._dismiss_blocking_modal(page)
                self._emit(
                    f"Pointer click on the visible {panel_name} panel was blocked "
                    f"({type(exc).__name__}); trying keyboard activation."
                )
                try:
                    file_panel.press("Enter", timeout=2500)
                except Exception as keyboard_exc:
                    self._emit(
                        f"Could not activate visible {panel_name} panel "
                        f"({type(keyboard_exc).__name__})."
                    )
                    return OfficialDownloadResult(
                        [],
                        f"The visible {panel_name} panel could not be activated by "
                        "pointer or keyboard; check whether the lesson is still accessible.",
                    )

        try:
            page.locator(LECTURE_VIDEO_LINK_WAIT_SELECTOR).first.wait_for(
                state="visible", timeout=10000
            )
        except PlaywrightTimeoutError:
            pass

        safe_title = sanitize_filename(title)

        # Select only among visible video download choices in Coursera's official UI.
        fast_links = page.locator(OFFICIAL_DOWNLOAD_FAST_LINKS_SELECTOR).all()
        video_options = self._collect_video_download_options(fast_links)
        if not video_options:
            video_options = self._collect_video_download_options(
                page.locator(GENERIC_BUTTON_SELECTOR).all()
            )

        preferred_quality = self.db.get_setting("preferred_quality", "Highest available")
        selected_video = _choose_video_download(video_options, preferred_quality)
        if selected_video is None:
            return OfficialDownloadResult(
                [],
                f"The {panel_name} panel opened, but no visible official video-download option was found.",
                tab_bar_hydrated=tab_bar_hydrated,
            )

        lesson_key = hashlib.sha256(lesson_url.encode("utf-8")).hexdigest()[:12]
        video_path = self.staging_dir / f"{safe_title}_{lesson_key}.mp4"
        context = getattr(page, "context", None)
        old_pages = set(context.pages) if context is not None else set()
        old_url = getattr(page, "url", "")
        opened_pages: list[Page] = []
        downloads: list[Download] = []

        def on_opened_page(opened: Page) -> None:
            if not self._is_allowed_download_tab_url(getattr(opened, "url", "") or ""):
                return
            opened_pages.append(opened)
            try:
                opened.on("download", on_download)
            except Exception:
                pass

        def on_download(download: Download) -> None:
            downloads.append(download)

        page.on("download", on_download)
        if context is not None:
            context.on("page", on_opened_page)
        click_error: Exception | None = None
        try:
            self._dismiss_blocking_modal(page)
            try:
                selected_video.locator.click(timeout=10000)
            except Exception as first_click_exc:
                err_str = str(first_click_exc).lower()
                if "intercepts pointer events" in err_str or "cds-modal" in err_str:
                    if self._dismiss_blocking_modal(page):
                        selected_video.locator.click(timeout=6000)
                    else:
                        raise
                else:
                    raise
            deadline = time.monotonic() + 8
            while not downloads and not opened_pages and time.monotonic() < deadline:
                page.wait_for_timeout(100)
        except Exception as exc:
            click_error = exc
        finally:
            page.remove_listener("download", on_download)
            for opened in opened_pages:
                try:
                    opened.remove_listener("download", on_download)
                except Exception:
                    pass
            if context is not None:
                context.remove_listener("page", on_opened_page)

        player_page: Page | None = None
        extra_pages: tuple[Page, ...] = ()
        if downloads:
            download = downloads[0]
            extra_pages = tuple(opened_pages)
        else:
            new_pages = opened_pages
            if not new_pages and context is not None:
                new_pages = [
                    opened
                    for opened in context.pages
                    if opened not in old_pages
                    and self._is_allowed_download_tab_url(getattr(opened, "url", "") or "")
                ]
            player_page = new_pages[0] if new_pages else page
            if new_pages or getattr(page, "url", "") != old_url:
                download, player_message = self._start_native_player_download(player_page)
                if download is None:
                    if new_pages:
                        try:
                            player_page.close()
                        except Exception:
                            pass
                    return OfficialDownloadResult([], player_message)
            else:
                error_detail = (
                    f" ({type(click_error).__name__}: {click_error})"
                    if click_error
                    else ""
                )
                return OfficialDownloadResult(
                    [],
                    "The official video download control did not start a browser download "
                    f"or open a player{error_detail}.",
                )
        if extra_pages or (player_page is not None and player_page is not page):
            self._restore_course_page_focus(page)
        return OfficialDownloadResult(
            [],
            "Official video download started.",
            pending_download=_PendingOfficialDownload(
                download=download,
                video_path=video_path,
                title=title,
                lesson_url=lesson_url,
                page=page,
                attempt=_attempt,
                player_page=player_page if player_page is not page else None,
                extra_pages=extra_pages,
            ),
        )

    def _complete_official_lesson_download(
        self, pending: _PendingOfficialDownload
    ) -> OfficialDownloadResult:
        if self._stop_event.is_set():
            return OfficialDownloadResult(
                [],
                "Download cancelled because stop was requested.",
                retryable=False,
            )
        save_done = threading.Event()

        def _watch_stop_or_timeout() -> None:
            deadline = time.monotonic() + 600.0
            while not save_done.is_set():
                if self._stop_event.is_set() or time.monotonic() >= deadline:
                    if hasattr(pending.download, "cancel"):
                        try:
                            pending.download.cancel()
                        except Exception:
                            pass
                    break
                save_done.wait(timeout=0.5)

        watchdog = threading.Thread(target=_watch_stop_or_timeout, daemon=True)
        watchdog.start()
        try:
            pending.download.save_as(str(pending.video_path))
            if self._stop_event.is_set():
                pending.video_path.unlink(missing_ok=True)
                return OfficialDownloadResult(
                    [],
                    "Download aborted because stop was requested.",
                    retryable=False,
                )
        except Exception as save_exc:
            recovered = False
            dl_failure = None
            if hasattr(pending.download, "failure"):
                try:
                    dl_failure = pending.download.failure()
                except Exception:
                    dl_failure = None
            suggested = getattr(pending.download, "suggested_filename", "") or ""
            if suggested and not dl_failure and not self._stop_event.is_set():
                dl_candidate = Path.home() / "Downloads" / Path(suggested).name
                try:
                    has_partial = any(
                        Path(f"{dl_candidate}{ext}").exists()
                        for ext in (".crdownload", ".part", ".tmp")
                    ) or any(
                        p.suffix.lower() in {".crdownload", ".part", ".tmp"}
                        and p.name.startswith(dl_candidate.stem)
                        for p in dl_candidate.parent.iterdir()
                    ) if dl_candidate.parent.is_dir() else False
                    if (
                        not has_partial
                        and dl_candidate.is_file()
                        and (time.time() - dl_candidate.stat().st_mtime) < 120
                    ):
                        size1 = dl_candidate.stat().st_size
                        time.sleep(0.5)
                        size2 = dl_candidate.stat().st_size
                        if size1 > 0 and size1 == size2:
                            shutil.move(str(dl_candidate), str(pending.video_path))
                            recovered = pending.video_path.is_file()
                except Exception:
                    recovered = False
            if not recovered:
                return OfficialDownloadResult(
                    [],
                    f"Coursera started a browser download, but the file could not be saved ({type(save_exc).__name__}).",
                )
        finally:
            save_done.set()
            pages_to_close = list(pending.extra_pages)
            if pending.player_page is not None:
                pages_to_close.append(pending.player_page)
            for opened_page in pages_to_close:
                try:
                    if not opened_page.is_closed():
                        opened_page.close()
                except Exception:
                    pass

        if not pending.video_path.is_file() or pending.video_path.stat().st_size == 0:
            return OfficialDownloadResult(
                [],
                "Coursera's download action returned an empty or missing video file.",
            )
        video_probe = self._probe_video(pending.video_path, full_decode=True)
        if not video_probe.is_valid:
            error = video_probe.error or "video integrity verification failed"
            if "not found on PATH" in error:
                return OfficialDownloadResult(
                    [],
                    f"The video downloaded but could not be verified because {error}",
                    retryable=False,
                )
            if error == "FFmpeg decode test timed out.":
                return OfficialDownloadResult(
                    [],
                    f"The downloaded video could not be verified before timeout: {error}",
                    retryable=False,
                )
            if pending.attempt == 0:
                self._emit(
                    f"{pending.title}: file failed integrity check; "
                    "retrying the official download once."
                )
                pending.video_path.unlink(missing_ok=True)
                return self._download_official_lesson(
                    pending.page,
                    pending.lesson_url,
                    pending.title,
                    _attempt=1,
                )
            pending.video_path.unlink(missing_ok=True)
            return OfficialDownloadResult(
                [],
                f"The downloaded video failed integrity verification after one retry: {error}",
                retryable=False,
            )
        message = (
            f"Official video downloaded and verified ({video_probe.resolution}; "
            f"{video_probe.duration_seconds:.1f} seconds)."
        )
        return OfficialDownloadResult([pending.video_path], message, video_probe)

    def _start_native_player_download(
        self, player_page: Page
    ) -> tuple[Download | None, str]:
        """Start the visible native-player download without waiting for completion."""
        try:
            self._mute_page_audio(player_page)
            video = player_page.locator(VIDEO_SELECTOR).first
            video.wait_for(state="visible", timeout=10000)
            player_page.wait_for_function(
                """() => {
                    const video = document.querySelector("video");
                    return video
                        && video.readyState >= 2
                        && video.videoWidth > 0
                        && video.videoHeight > 0;
                }""",
                timeout=30000,
            )
        except PlaywrightTimeoutError:
            return (
                None,
                "Coursera opened a video preview, but the video did not finish loading "
                "before the download attempt.",
            )
        except Exception as exc:
            return (
                None,
                "Coursera opened a video preview, but its video could not be prepared "
                f"({type(exc).__name__}).",
            )

        try:
            if hasattr(player_page, "evaluate"):
                dom_dl_info = player_page.evaluate(
                    """() => {
                        const v = document.querySelector('video');
                        const src = v ? (v.currentSrc || v.src || '') : '';
                        const btn = Array.from(document.querySelectorAll('a[download], button[aria-label*="Download" i]'))
                            .find(el => el.offsetParent !== null);
                        if (btn) {
                            return { mode: 'dom_btn' };
                        }
                        if (src && (src.startsWith('https:') || src.startsWith('blob:'))) {
                            return { mode: 'anchor', src };
                        }
                        return null;
                    }"""
                )
                if isinstance(dom_dl_info, dict) and dom_dl_info.get("mode") in {"dom_btn", "anchor"}:
                    try:
                        with player_page.expect_download(timeout=4000) as dom_dl_info_ev:
                            player_page.evaluate(
                                """(info) => {
                                    if (info.mode === 'dom_btn') {
                                        const btn = Array.from(document.querySelectorAll('a[download], button[aria-label*="Download" i]'))
                                            .find(el => el.offsetParent !== null);
                                        if (btn) btn.click();
                                        return;
                                    }
                                    const a = document.createElement('a');
                                    a.href = info.src;
                                    a.download = 'lecture_video.mp4';
                                    a.style.display = 'none';
                                    document.body.appendChild(a);
                                    a.click();
                                    a.remove();
                                }""",
                                dom_dl_info,
                            )
                        return (
                            dom_dl_info_ev.value,
                            "Downloaded using Coursera's official file panel and DOM video download control.",
                        )
                    except PlaywrightTimeoutError:
                        pass
                    except Exception:
                        pass

            bounds = video.bounding_box()
            if not bounds or bounds["width"] < 100 or bounds["height"] < 80:
                return None, "Coursera opened a video preview, but its native player controls were not visible."

            menu_x = bounds["x"] + bounds["width"] - 24
            menu_y = bounds["y"] + bounds["height"] - 58
            player_page.mouse.move(menu_x, menu_y)
            player_page.wait_for_timeout(250)
            player_page.mouse.click(menu_x, menu_y)
            player_page.wait_for_timeout(250)

            download_x = bounds["x"] + bounds["width"] - 105
            download_y = bounds["y"] + bounds["height"] - 143
            try:
                with player_page.expect_download(timeout=10000) as download_info:
                    player_page.mouse.click(download_x, download_y)
                return (
                    download_info.value,
                    "Downloaded using Coursera's official file panel and Chrome video-player Download control.",
                )
            except PlaywrightTimeoutError:
                return (
                    None,
                    "Chrome's native-player Download control was selected, but no browser "
                    "download started.",
                )
        except Exception as exc:
            return (
                None,
                "Coursera's native-player Download control failed "
                f"({type(exc).__name__}).",
            )

    def _collect_video_download_options(
        self, links: list[Locator]
    ) -> list[_VideoDownloadOption]:
        options: list[_VideoDownloadOption] = []
        for link in links:
            if not link.is_visible():
                continue
            control_metadata = " ".join(
                filter(
                    None,
                    [
                        link.inner_text().strip(),
                        link.get_attribute("aria-label") or "",
                        link.get_attribute("title") or "",
                        link.get_attribute("download") or "",
                    ],
                )
            )
            row_metadata = self._find_file_row(link, r"\blecture\s+video\b|\.mp4\b")
            metadata = " ".join(filter(None, (control_metadata, row_metadata)))
            if not row_metadata and not _is_video_download(control_metadata):
                continue
            if not _is_video_download(metadata):
                continue
            if not self._is_download_action(link):
                continue
            options.append(
                _VideoDownloadOption(
                    locator=link,
                    height=_quality_height(metadata),
                )
            )
        return options

    @staticmethod
    def _find_file_row(control: Locator, pattern: str) -> str:
        """Read visible parent labels so icon-only controls can be matched to file rows."""
        try:
            row = control.locator("xpath=..")
            for _ in range(4):
                if not row.is_visible():
                    break
                text = row.inner_text(timeout=1000).strip()
                if re.search(pattern, text, re.IGNORECASE):
                    return text
                row = row.locator("xpath=..")
        except Exception:
            return ""
        return ""

    @staticmethod
    def _is_only_file_action_in_row(
        control: Locator, pattern: str = r"\blecture\s+video\b|\.mp4\b"
    ) -> bool:
        """Accept an unlabeled download icon when it is the row's only button action."""
        try:
            row = control.locator("xpath=..")
            for _ in range(4):
                if not row.is_visible():
                    return False
                text = row.inner_text(timeout=1000)
                if re.search(pattern, text, re.IGNORECASE):
                    return row.locator(GENERIC_BUTTON_SELECTOR).count() == 1
                row = row.locator("xpath=..")
        except Exception:
            return False
        return False

    @classmethod
    def _is_download_action(
        cls, control: Locator, pattern: str = r"\blecture\s+video\b|\.mp4\b"
    ) -> bool:
        """Reject the file-row preview link; prefer its explicit download action."""
        metadata = " ".join(
            filter(
                None,
                [
                    control.inner_text().strip(),
                    control.get_attribute("aria-label") or "",
                    control.get_attribute("title") or "",
                ],
            )
        )
        return bool(
            control.get_attribute("download") is not None
            or re.search(r"\bdownload\b", metadata, re.IGNORECASE)
            or cls._is_only_file_action_in_row(control, pattern)
        )

    def _restore_course_page_focus(self, page: Page) -> None:
        try:
            page.bring_to_front()
        except Exception as exc:
            self._emit(
                "The official download started, but the browser could not return "
                f"to the course tab ({type(exc).__name__})."
            )

    def _queue_module_video_download(
        self,
        page: Page,
        course: DiscoveredCourse,
        mod_name: str,
        course_folder: str,
        mod_id: int,
        mod_folder: str,
        lesson: DiscoveredLesson,
        pending_imports: deque[_QueuedVideoImport],
        retry_lessons: dict[str, DiscoveredLesson],
    ) -> bool:
        self.video_lesson_count += 1
        self.current_lesson = lesson.title
        self._emit(f"Processing: {lesson.title}")
        if getattr(self, "_course_downloads_unavailable", False):
            self._download_unavailable_urls.add(lesson.url)
            self._emit(
                f"{lesson.title}: skipping download check (course does not offer official downloads)."
            )
            if self._auto_complete_videos:
                self._ensure_video_completed_in_run(page, course, mod_name, lesson)
            return True
        try:
            result = self._start_official_lesson_download(page, lesson.url, lesson.title)
            if result.pending_download is None:
                self._emit(f"{lesson.title}: {result.message}")
                if result.fatal:
                    self.failed_count += 1
                    self._emit(
                        "Stopping this run because the lesson page or Coursera browser session is unavailable."
                    )
                    self._stop_event.set()
                    return False
                lowered = result.message.lower()
                if (
                    "no visible official video-download option" in lowered
                    or "did not show a visible files or downloads panel" in lowered
                ):
                    self.failed_count += 1
                    self._download_unavailable_urls.add(lesson.url)
                    if result.tab_bar_hydrated:
                        self._course_no_download_streak = getattr(
                            self, "_course_no_download_streak", 0
                        ) + 1
                        if self._course_no_download_streak >= 3 and not getattr(
                            self, "_course_downloads_unavailable", False
                        ):
                            self._course_downloads_unavailable = True
                            self._emit(
                                f"Course '{course.title}' does not offer official video downloads "
                                "(3 consecutive videos had no Files/Downloads panel); skipping download "
                                "checks for remaining videos in this course."
                            )
                else:
                    retry_lessons[lesson.url] = lesson
                    self._emit(f"{lesson.title}: will retry once after scanning this module.")
                if self._auto_complete_videos:
                    self._ensure_video_completed_in_run(page, course, mod_name, lesson)
                return True

            self._course_no_download_streak = 0
            self._course_downloads_unavailable = False
            queued = _QueuedVideoImport(
                download=result.pending_download,
                course_folder=course_folder,
                module_id=mod_id,
                module_folder=mod_folder,
                lesson=lesson,
                course=course,
                module_name=mod_name,
            )
            pending_imports.append(queued)
            self._emit(
                f"{lesson.title}: official download started; "
                f"{len(pending_imports)} download(s) in the queue."
            )
            if self._auto_complete_videos:
                self._ensure_video_completed_in_run(page, course, mod_name, lesson)
            if len(pending_imports) >= MAX_PENDING_OFFICIAL_DOWNLOADS:
                oldest = pending_imports.popleft()
                if not self._finish_queued_video_import(oldest):
                    if oldest.retry_after_finish_failure:
                        retry_lessons[oldest.lesson.url] = oldest.lesson
                    else:
                        self.failed_count += 1
        except Exception as exc:
            self._emit(f"Error on '{lesson.title}': {exc}")
            retry_lessons[lesson.url] = lesson
            self._emit(f"{lesson.title}: will retry once after scanning this module.")
        return True

    def _retry_module_missed_videos(
        self,
        page: Page,
        course: DiscoveredCourse,
        mod_name: str,
        course_folder: str,
        mod_id: int,
        mod_folder: str,
        retry_lessons: dict[str, DiscoveredLesson],
    ) -> None:
        if self._stop_event.is_set():
            return
        for lesson in retry_lessons.values():
            if self._find_existing_lesson(mod_id, lesson) is not None:
                continue
            self._emit(f"Module check: retrying missed video once: {lesson.title}")
            try:
                retry_result = self._start_official_lesson_download(
                    page, lesson.url, lesson.title, _attempt=1
                )
            except Exception as exc:
                self.failed_count += 1
                self._emit(f"{lesson.title}: retry failed ({type(exc).__name__}).")
                continue
            if retry_result.pending_download is None:
                self.failed_count += 1
                self._emit(f"{lesson.title}: retry failed: {retry_result.message}")
                if retry_result.fatal:
                    self._stop_event.set()
                    break
                if self._auto_complete_videos:
                    self._ensure_video_completed_in_run(page, course, mod_name, lesson)
                continue
            retry_queued = _QueuedVideoImport(
                download=retry_result.pending_download,
                course_folder=course_folder,
                module_id=mod_id,
                module_folder=mod_folder,
                lesson=lesson,
                course=course,
                module_name=mod_name,
            )
            if not self._finish_queued_video_import(retry_queued):
                self.failed_count += 1
            if self._auto_complete_videos:
                self._ensure_video_completed_in_run(page, course, mod_name, lesson)
