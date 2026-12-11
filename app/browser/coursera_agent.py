"""Autonomous Coursera Study Agent task queue and lesson processor."""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from playwright.sync_api import Page

from app.browser.agent_state import AgentStateMixin
from app.browser.course_discovery import (
    DiscoveredCourse,
    DiscoveredLesson,
    DiscoveredModule,
    _extract_course_slug,
    discover_course_modules,
    discover_enrolled_courses,
    discover_my_learning_specializations,
    discover_page_specializations,
    discover_specialization_courses,
    ensure_free_course_enrolled,
    is_google_it_support_course,
)
from app.browser.lesson_classifier import is_completable_non_video, is_graded_or_quiz
from app.browser.lesson_completion import (
    _MUTE_MEDIA_SCRIPT as _MUTE_MEDIA_SCRIPT,
)
from app.browser.lesson_completion import (
    LessonCompletionMixin,
)
from app.browser.library_audit import LibraryAuditMixin
from app.browser.official_downloads import (
    MAX_PENDING_OFFICIAL_DOWNLOADS as MAX_PENDING_OFFICIAL_DOWNLOADS,
)
from app.browser.official_downloads import (
    OfficialDownloadMixin,
    _QueuedVideoImport,
)
from app.browser.official_downloads import (
    OfficialDownloadResult as OfficialDownloadResult,
)
from app.browser.official_downloads import (
    _choose_video_download as _choose_video_download,
)
from app.browser.official_downloads import (
    _is_video_download as _is_video_download,
)
from app.browser.official_downloads import (
    _PendingOfficialDownload as _PendingOfficialDownload,
)
from app.browser.official_downloads import (
    _quality_height as _quality_height,
)
from app.browser.official_downloads import (
    _VideoDownloadOption as _VideoDownloadOption,
)
from app.browser.session_manager import BrowserSessionManager
from app.browser.turbo_pipeline import TurboPipelineMixin
from app.connectivity import check_internet
from app.database import Database
from app.ffprobe_checker import VideoProbeResult, probe_video
from app.organizer import compute_sha256, import_files_to_module
from app.runtime_helpers import KeepAwakeGuard


class CourseraAutonomousAgent(
    AgentStateMixin,
    LessonCompletionMixin,
    OfficialDownloadMixin,
    LibraryAuditMixin,
    TurboPipelineMixin,
):
    """Processes enrolled Coursera video lessons using a bounded official-download queue."""

    def __init__(
        self,
        db: Database,
        session: BrowserSessionManager,
        library_root: Path,
        staging_dir: Path,
        on_progress: Callable[[str], None] | None = None,
        on_finished: Callable[[], None] | None = None,
        on_courses_discovered: Callable[[list[DiscoveredCourse]], None] | None = None,
        extra_library_roots: list[Path] | None = None,
        on_course_stats: Callable[[dict[str, Any]], None] | None = None,
        report_dir: Path | None = None,
    ) -> None:
        self.db = db
        self.session = session
        self.library_root = library_root
        self.extra_library_roots = [Path(p) for p in (extra_library_roots or [])]
        self.staging_dir = staging_dir
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        self.report_dir = Path(report_dir) if report_dir else (self.staging_dir.parent / "reports")
        self.on_progress = on_progress
        self.on_finished = on_finished
        self.on_courses_discovered = on_courses_discovered
        self.on_course_stats = on_course_stats

        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._lifecycle_lock = threading.Lock()
        self._thread: threading.Thread | None = None

        self._auto_complete_videos: bool = False
        self._download_videos: bool = True
        self._auto_enroll: bool = False
        self._keep_awake: bool = True
        self._final_verify: bool = False
        self._keep_awake_guard = KeepAwakeGuard()
        self.completed_count = 0
        self.readings_completed_count = 0
        self.failed_count = 0
        self.video_lesson_count = 0
        self.non_video_skipped_count = 0
        self._verified_this_run: set[tuple[int, str]] = set()
        self._completion_failed_urls: set[str] = set()
        self._completion_succeeded_urls: set[str] = set()
        self._locked_item_urls: set[str] = set()
        self._had_scan_or_verify_error: bool = False
        self._failed_item_records: dict[str, dict[str, Any]] = {}
        self._pending_manual_items: list[tuple[str, str]] = []
        self._pending_manual_records: list[dict[str, str]] = []
        self._visited_course_titles: set[str] = set()
        self._course_stats: dict[str, Any] = {}
        self._checkpoint_course_queue: list[DiscoveredCourse] = []
        self._resumed_completed_course_keys: set[str] = set()
        self._resumed_verified_course_keys: set[str] = set()
        self._resumed_completed_urls: dict[str, set[str]] = {}
        self._consecutive_failures: int = 0
        self._circuit_breaker_threshold: int = 5
        self._circuit_breaker_trips: int = 0
        self._download_unavailable_urls: set[str] = set()
        self._course_no_download_streak: int = 0
        self._course_downloads_unavailable: bool = False
        self._has_pending_downloads: bool = False
        self.current_course = "Idle"
        self.current_module = "Idle"
        self.current_lesson = "Idle"

    @staticmethod
    def _probe_video(path: Path, full_decode: bool = True) -> VideoProbeResult:
        return probe_video(path, full_decode=full_decode)

    @staticmethod
    def _compute_sha256(path: Path) -> str:
        return compute_sha256(path)

    @staticmethod
    def _import_files_to_module(**kwargs: Any) -> Any:
        return import_files_to_module(**kwargs)

    @staticmethod
    def _check_internet(timeout: float = 2.0) -> bool:
        return check_internet(timeout=timeout)

    @staticmethod
    def _discover_specialization_courses(page: Page, spec_url: str) -> list[DiscoveredCourse]:
        return discover_specialization_courses(page, spec_url)

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _reset_run_state(
        self,
        *,
        auto_complete_videos: bool,
        download_videos: bool,
        auto_enroll: bool,
        keep_awake: bool,
        final_verify: bool = False,
    ) -> None:
        self._auto_complete_videos = auto_complete_videos
        self._download_videos = download_videos
        self._auto_enroll = auto_enroll
        self._keep_awake = keep_awake
        self._final_verify = final_verify
        self._stop_event.clear()
        self._pause_event.clear()
        self.completed_count = 0
        self.readings_completed_count = 0
        self.failed_count = 0
        self.video_lesson_count = 0
        self.non_video_skipped_count = 0
        self._verified_this_run.clear()
        self._completion_failed_urls.clear()
        self._completion_succeeded_urls.clear()
        self._locked_item_urls.clear()
        self._had_scan_or_verify_error = False
        self._failed_item_records.clear()
        self._pending_manual_items.clear()
        self._pending_manual_records.clear()
        self._visited_course_titles.clear()
        self._course_stats.clear()
        self._checkpoint_course_queue = []
        self._resumed_completed_course_keys.clear()
        self._resumed_verified_course_keys.clear()
        self._resumed_completed_urls.clear()
        self._consecutive_failures = 0
        self._circuit_breaker_trips = 0
        self._download_unavailable_urls.clear()
        self._course_no_download_streak = 0
        self._course_downloads_unavailable = False
        self._has_pending_downloads = False

    def _start_worker(
        self,
        target: Callable[..., None],
        args: tuple[Any, ...] = (),
        *,
        auto_complete_videos: bool,
        download_videos: bool,
        auto_enroll: bool,
        keep_awake: bool,
        final_verify: bool = False,
        initial_video_count: int = 0,
    ) -> bool:
        with self._lifecycle_lock:
            if self.is_running:
                return False
            self._reset_run_state(
                auto_complete_videos=auto_complete_videos,
                download_videos=download_videos,
                auto_enroll=auto_enroll,
                keep_awake=keep_awake,
                final_verify=final_verify,
            )
            self.video_lesson_count = initial_video_count
            self._thread = threading.Thread(target=target, args=args, daemon=True)
            self._thread.start()
            return True

    def start(
        self,
        courses: list[DiscoveredCourse] | DiscoveredCourse,
        auto_complete_videos: bool = False,
        download_videos: bool = True,
        auto_enroll: bool = False,
        keep_awake: bool = True,
        final_verify: bool = False,
    ) -> None:
        course_list = [courses] if isinstance(courses, DiscoveredCourse) else list(courses)
        if not self._start_worker(
            self._run_in_browser_thread,
            (course_list, False, False),
            auto_complete_videos=auto_complete_videos,
            download_videos=download_videos,
            auto_enroll=auto_enroll,
            keep_awake=keep_awake,
            final_verify=final_verify,
        ):
            self._emit("A Coursera batch is already running; wait for it to finish before starting another run.")

    def start_google_it_support_courses(
        self,
        auto_complete_videos: bool = False,
        download_videos: bool = True,
        auto_enroll: bool = False,
        keep_awake: bool = True,
        final_verify: bool = False,
    ) -> None:
        """Scan My Learning, then process only the configured Google IT Support courses."""
        if self.is_running:
            self._emit("A Coursera batch is already running; wait for it to finish before starting another run.")
            return
        self._start_worker(
            self._run_google_it_support_courses_in_browser_thread,
            auto_complete_videos=auto_complete_videos,
            download_videos=download_videos,
            auto_enroll=auto_enroll,
            keep_awake=keep_awake,
            final_verify=final_verify,
        )

    def start_all_enrolled_courses(
        self,
        auto_complete_videos: bool = True,
        download_videos: bool = False,
        auto_enroll: bool = True,
        keep_awake: bool = True,
        final_verify: bool = False,
    ) -> None:
        """Scan My Learning, then process every enrolled course without download restrictions."""
        if self.is_running:
            self._emit("A Coursera batch is already running; wait for it to finish before starting another run.")
            return
        self._start_worker(
            self._run_all_enrolled_courses_in_browser_thread,
            auto_complete_videos=auto_complete_videos,
            download_videos=download_videos,
            auto_enroll=auto_enroll,
            keep_awake=keep_awake,
            final_verify=final_verify,
        )

    def start_resume_from_checkpoint(
        self,
        keep_awake: bool = True,
        final_verify: bool | None = None,
        force_no_download: bool = False,
    ) -> int:
        """Resume an interrupted run directly from the SQLite checkpoint without rescanning My Learning."""
        if self.is_running:
            self._emit("A Coursera batch is already running; wait for it to finish before resuming.")
            return 0
        ckpt = self.db.load_run_checkpoint() if hasattr(self.db, "load_run_checkpoint") else None
        if not isinstance(ckpt, dict):
            self._emit("No interrupted run checkpoint saved to resume.")
            return 0

        raw_queue = ckpt.get("course_queue")
        courses: list[DiscoveredCourse] = []
        if isinstance(raw_queue, list):
            for item in raw_queue:
                if isinstance(item, dict) and item.get("url"):
                    courses.append(
                        DiscoveredCourse(
                            title=str(item.get("title") or "Course"),
                            url=str(item.get("url") or ""),
                            is_completed=bool(item.get("is_completed", False)),
                            specialization_title=str(item.get("specialization_title") or ""),
                        )
                    )
        elif ckpt.get("course_url"):
            courses.append(
                DiscoveredCourse(
                    title=str(ckpt.get("course_title") or "Course"),
                    url=str(ckpt.get("course_url") or ""),
                    specialization_title=str(ckpt.get("specialization_title") or ""),
                )
            )
        if not courses:
            self._emit("Saved checkpoint does not contain any courses to resume.")
            return 0

        effective_final_verify = (
            bool(ckpt.get("final_verify", False)) if final_verify is None else bool(final_verify)
        )
        effective_download = False if force_no_download else bool(ckpt.get("download_videos", False))
        if self.on_courses_discovered:
            self.on_courses_discovered(courses)
        if not self._start_worker(
            self._run_in_browser_thread,
            (courses, True, False),
            auto_complete_videos=bool(ckpt.get("auto_complete_videos", True)),
            download_videos=effective_download,
            auto_enroll=bool(ckpt.get("auto_enroll", True)),
            keep_awake=keep_awake,
            final_verify=effective_final_verify,
        ):
            self._emit("A Coursera batch is already running; wait for it to finish before resuming.")
            return 0
        return len(courses)

    def start_retry_failed_items(self, keep_awake: bool = True) -> int:
        """Retry only persisted failed auto-completion items without rescanning courses."""
        if self.is_running:
            self._emit("A Coursera batch is already running; wait for it to finish before retrying failed items.")
            return 0
        failed_items = self.db.load_failed_items() if hasattr(self.db, "load_failed_items") else []
        if not failed_items:
            self._emit("No failed items saved to retry.")
            return 0
        self._start_worker(
            self._run_retry_failed_items_in_browser_thread,
            (failed_items,),
            auto_complete_videos=True,
            download_videos=False,
            auto_enroll=False,
            keep_awake=keep_awake,
            initial_video_count=len(failed_items),
        )
        return len(failed_items)

    def pause(self) -> None:
        self._pause_event.set()
        self._emit("Agent paused.")

    def resume(self) -> None:
        self._pause_event.clear()
        self._emit("Agent resumed.")

    def stop(self) -> None:
        self._stop_event.set()
        self._pause_event.clear()
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=4.0)
            if thread.is_alive():
                self._emit("Stop requested; waiting for the current browser operation to finish.")
                return
        self._thread = None
        self._emit("Agent stopped.")

    def _emit(self, msg: str) -> None:
        self.db.log_activity("AGENT", msg)
        if self.on_progress:
            self.on_progress(msg)

    def _run_retry_failed_items_in_browser_thread(
        self, failed_items: list[dict[str, Any]]
    ) -> None:
        try:
            self.session.run_browser_task(lambda: self._execute_retry_failed_items(failed_items))
        except Exception as exc:
            self._emit(f"Retry failed worker stopped unexpectedly: {exc}")

    def _run_in_browser_thread(
        self,
        courses: list[DiscoveredCourse],
        resume_from_checkpoint: bool = False,
        auto_discovered: bool = True,
    ) -> None:
        try:
            if resume_from_checkpoint:
                self.session.run_browser_task(
                    lambda: self._run_courses(courses, resume_from_checkpoint=True)
                )
            elif not auto_discovered:
                self.session.run_browser_task(
                    lambda: self._run_courses(courses, auto_discovered=False)
                )
            else:
                self.session.run_browser_task(lambda: self._run_courses(courses))
        except Exception as exc:
            self._emit(f"Browser worker stopped unexpectedly: {exc}")

    def _run_google_it_support_courses_in_browser_thread(self) -> None:
        try:
            def scan_and_run() -> None:
                page = self.session.open_browser()
                enrolled_courses = discover_enrolled_courses(page)
                courses = [c for c in enrolled_courses if is_google_it_support_course(c)]
                self._emit(
                    f"My Learning scan found {len(enrolled_courses)} enrolled course(s); "
                    f"{len(courses)} Google IT Support course(s) matched the allowlist."
                )
                for course in enrolled_courses:
                    if not is_google_it_support_course(course):
                        self._emit(f"Skipping out-of-scope course: {course.title}")
                if self.on_courses_discovered:
                    self.on_courses_discovered(enrolled_courses)
                self._run_courses(courses)

            self.session.run_browser_task(scan_and_run)
        except Exception as exc:
            self._emit(f"Browser worker stopped unexpectedly: {exc}")

    def _run_all_enrolled_courses_in_browser_thread(self) -> None:
        try:
            def scan_and_run() -> None:
                page = self.session.open_browser()
                enrolled_courses = list(discover_enrolled_courses(page))
                if self._auto_enroll:
                    seen_urls = {c.url.lower() for c in enrolled_courses}
                    seen_slugs = {(_extract_course_slug(c.url) or c.url).lower() for c in enrolled_courses}
                    completed_slugs = {
                        (_extract_course_slug(c.url) or c.url).lower()
                        for c in enrolled_courses
                        if getattr(c, "is_completed", False)
                    }
                    completed_slugs.update(self._precache_completed_tab_courses(page))
                    try:
                        spec_urls = discover_my_learning_specializations(page)
                    except Exception:
                        spec_urls = []
                    for spec_url in spec_urls:
                        for spec_course in self._collect_cached_or_live_spec_courses(page, spec_url):
                            sib_slug = (_extract_course_slug(spec_course.url) or spec_course.url).lower()
                            if (
                                spec_course.url.lower() in seen_urls
                                or sib_slug in seen_slugs
                                or sib_slug in completed_slugs
                                or getattr(spec_course, "is_completed", False)
                                or self._is_course_completed_cached_for_mode(sib_slug)
                            ):
                                continue
                            seen_urls.add(spec_course.url.lower())
                            seen_slugs.add(sib_slug)
                            enrolled_courses.append(spec_course)
                            self._emit(f"Found specialization course to check/enroll: {spec_course.title}")
                self._emit(f"My Learning scan found {len(enrolled_courses)} course(s).")
                if self.on_courses_discovered:
                    self.on_courses_discovered(enrolled_courses)
                self._run_courses(enrolled_courses)

            self.session.run_browser_task(scan_and_run)
        except Exception as exc:
            self._emit(f"Browser worker stopped unexpectedly: {exc}")

    def _run_courses(
        self,
        courses: list[DiscoveredCourse],
        *,
        resume_from_checkpoint: bool = False,
        auto_discovered: bool = True,
    ) -> None:
        run_started_iso = datetime.now().isoformat(timespec="seconds")
        run_started_mono = time.monotonic()
        total_videos = 0
        processed_courses = 0
        courses_cached_skipped = 0
        run_completed_normally = False
        try:
            base_dir = Path(__file__).resolve().parents[2]
            if (base_dir / ".locked_client").exists():
                import sys
                kit_dir = base_dir / "license_kit"
                if kit_dir.exists() and str(kit_dir) not in sys.path:
                    sys.path.insert(0, str(kit_dir))
                from account_bind import enforce_bound_account_on_page
                acct_ok, acct_msg = enforce_bound_account_on_page(self.session.open_browser(), base_dir)
                if acct_msg:
                    self._emit(acct_msg)
                if not acct_ok:
                    return
            if self._keep_awake and self._keep_awake_guard.acquire():
                self._emit("Keep-awake active: PC sleep prevented during run.")
            self._sync_offline_library_roots()
            self.cleanup_stale_staging()
            prev_ckpt = self._hydrate_checkpoint_state() if resume_from_checkpoint else None
            self._log_checkpoint_banner(prev_ckpt)
            course_queue = list(courses)
            if not resume_from_checkpoint and auto_discovered:
                ibm_cyber = [
                    c
                    for c in course_queue
                    if "ibm" in f"{c.title} {c.url}".lower()
                    and "cyber" in f"{c.title} {c.url}".lower()
                ]
                if ibm_cyber:
                    ibm_set = {id(c) for c in ibm_cyber}
                    course_queue = ibm_cyber + [c for c in course_queue if id(c) not in ibm_set]
            self._checkpoint_course_queue = course_queue
            if course_queue:
                self._save_checkpoint_snapshot(
                    course_title=course_queue[0].title,
                    course_url=course_queue[0].url,
                    phase=str((prev_ckpt or {}).get("phase") or "courses"),
                )
            queued_slugs = {(_extract_course_slug(c.url) or c.url).lower() for c in course_queue}
            inspected_specs: set[str] = set()
            course_idx = 0
            while course_idx < len(course_queue):
                while self._pause_event.is_set() and not self._stop_event.is_set():
                    time.sleep(0.5)
                course = course_queue[course_idx]
                course_idx += 1
                if self._stop_event.is_set():
                    break
                if (base_dir / ".locked_client").exists():
                    from account_bind import check_live_session_allowed
                    live_ok, live_msg = check_live_session_allowed(base_dir)
                    if not live_ok:
                        self._emit(f"Session terminated remotely: {live_msg}")
                        self._stop_event.set()
                        break
                slug = _extract_course_slug(course.url)
                course_key = self._course_checkpoint_key(course)
                if self._skip_completed_course_if_cached(course, slug, course_key):
                    courses_cached_skipped += 1
                    continue

                self.current_course = course.title
                self.current_module = "Scanning modules"
                self._emit(f"Monitoring course modules: {course.title}")
                try:
                    page = self.session.open_browser()
                    modules = discover_course_modules(page, course.url)
                except Exception as exc:
                    if "has been closed" in str(exc).lower():
                        self._emit(f"Browser tab/window closed while scanning {course.title}; stopping run cleanly.")
                        self._stop_event.set()
                        break
                    self._had_scan_or_verify_error = True
                    self._emit(f"Failed to scan {course.title}: {exc}")
                    if not self._check_internet(timeout=2.0):
                        self._emit("Offline detected during course scan; pausing until internet returns.")
                        self._pause_event.set()
                    continue

                if not modules and self._auto_enroll and not self._stop_event.is_set():
                    self._emit(f"Course not yet enrolled; attempting free/sponsored auto-enroll: {course.title}")
                    try:
                        enrolled, enroll_msg = ensure_free_course_enrolled(page, course.url)
                    except Exception as exc:
                        if "has been closed" in str(exc).lower() or "targetclosederror" in type(exc).__name__.lower():
                            self._emit(f"Browser closed during auto-enroll for {course.title}; stopping run cleanly.")
                            self._stop_event.set()
                            break
                        enrolled, enroll_msg = False, f"Auto-enroll error: {exc}"
                    self._emit(f"{course.title}: {enroll_msg}")
                    if enrolled:
                        try:
                            modules = discover_course_modules(page, course.url)
                        except Exception as exc:
                            self._emit(f"Failed to scan {course.title} after enroll: {exc}")
                            continue

                parent_specs: list[str] = []
                if self._auto_enroll and not self._stop_event.is_set():
                    try:
                        parent_specs = discover_page_specializations(page)
                    except Exception:
                        parent_specs = []
                if parent_specs and not getattr(course, "specialization_title", ""):
                    spec_parts = [p for p in urlsplit(parent_specs[0]).path.split("/") if p]
                    if spec_parts:
                        course.specialization_title = spec_parts[-1].replace("-", " ").title()

                unique_lessons: dict[str, DiscoveredLesson] = {}
                for module in modules:
                    for lesson in module.lessons:
                        unique_lessons.setdefault(lesson.url, lesson)
                video_lessons = [lsn for lsn in unique_lessons.values() if lsn.is_video]
                video_count = len(video_lessons)
                completed_videos = sum(1 for lsn in video_lessons if lsn.is_completed)
                incomplete_videos = video_count - completed_videos
                completable_non_videos = [
                    lsn
                    for lsn in unique_lessons.values()
                    if not lsn.is_video
                    and not is_graded_or_quiz(lsn.content_type, lsn.title, lsn.url)
                    and is_completable_non_video(lsn.content_type, lsn.title, lsn.url)
                ]
                total_readings = len(completable_non_videos)
                completed_readings = sum(1 for lsn in completable_non_videos if lsn.is_completed)
                incomplete_readings = total_readings - completed_readings
                manual_left = sum(
                    1
                    for lsn in unique_lessons.values()
                    if not lsn.is_video
                    and not lsn.is_completed
                    and is_graded_or_quiz(lsn.content_type, lsn.title, lsn.url)
                )
                if not modules or video_count == 0:
                    self._emit(f"No video lessons found for {course.title}.")
                total_videos += video_count
                self._emit(
                    f"Scanned {course.title}: {len(modules)} module(s), "
                    f"{video_count} video(s) ({completed_videos} already green-checked, "
                    f"{incomplete_videos} remaining), {incomplete_readings} reading(s) remaining."
                )
                if not modules or (not self._auto_complete_videos and video_count == 0):
                    if (
                        course_key
                        and not self._stop_event.is_set()
                        and not self._pause_event.is_set()
                        and not self._had_scan_or_verify_error
                    ):
                        self._resumed_completed_course_keys.add(course_key)
                        self._save_checkpoint_snapshot(
                            course_title=course.title,
                            course_url=course.url,
                            module_name="No Completable Content",
                            phase="courses",
                        )
                    continue
                self._set_course_stats(
                    course.title,
                    "Running",
                    videos_done=completed_videos,
                    videos_total=video_count,
                    readings_done=completed_readings,
                    readings_total=total_readings,
                    manual_left=manual_left,
                    remaining_now=incomplete_videos + incomplete_readings,
                )
                self._emit_course_stats()
                self.current_course = course.title
                self._pending_manual_items = []
                self._run(course, modules=modules)
                if not self._stop_event.is_set():
                    self._visited_course_titles.add(course.title)
                if not self._stop_event.is_set() and self._download_videos:
                    self._audit_course_videos(course, modules)
                recheck_incomplete = 0
                unconfirmed_completable = any(
                    u not in self._completion_succeeded_urls and not lsn.is_completed
                    for u, lsn in unique_lessons.items()
                    if lsn.is_video
                    or (
                        not is_graded_or_quiz(lsn.content_type, lsn.title, lsn.url)
                        and is_completable_non_video(lsn.content_type, lsn.title, lsn.url)
                    )
                )
                force_live_verify = not self._download_videos and (incomplete_videos + incomplete_readings) > 0 and hasattr(page, "locator")
                needs_recheck = (
                    self._auto_complete_videos
                    and not self._stop_event.is_set()
                    and (any(u in self._completion_failed_urls for u in unique_lessons) or unconfirmed_completable or force_live_verify)
                )
                if needs_recheck:
                    res = self._ensure_course_fully_completed(course, ignore_in_memory_cache=force_live_verify)
                    if isinstance(res, int):
                        recheck_incomplete = res

                if self._pending_manual_items:
                    preview = ", ".join(t for _, t in self._pending_manual_items[:5])
                    more = f" (+{len(self._pending_manual_items) - 5} more)" if len(self._pending_manual_items) > 5 else ""
                    self._emit(
                        f"Manual quizzes/assignments remaining in {course.title}: "
                        f"{len(self._pending_manual_items)} item(s) ({preview}{more})."
                    )

                course_failed = sum(1 for u in unique_lessons if u in self._completion_failed_urls)
                final_status = (
                    "Stopped"
                    if self._stop_event.is_set()
                    else (f"Done ({course_failed} failed)" if course_failed > 0 else "Done")
                )
                self._emit_course_stats(status=final_status, eta_override="0s")

                if not self._stop_event.is_set() and slug and recheck_incomplete == 0 and course_failed == 0:
                    self._record_completed_course_history(course, slug)

                self._enqueue_sibling_specialization_courses(
                    page, parent_specs, inspected_specs, queued_slugs, course_queue, insert_at=course_idx
                )
                if not self._stop_event.is_set():
                    if course_failed == 0 and recheck_incomplete == 0:
                        self._resumed_completed_course_keys.add(course_key)
                        self._resumed_completed_urls.pop(course_key, None)
                    self._save_checkpoint_snapshot(
                        course_title=course.title,
                        course_url=course.url,
                        module_name="Course Complete" if (course_failed == 0 and recheck_incomplete == 0) else "Course Incomplete",
                        phase="courses",
                    )

                processed_courses += 1
            self._emit(
                f"Course-by-course run finished: {processed_courses} course(s), "
                f"{total_videos} video lesson(s) found."
            )
            if self._final_verify and not self._stop_event.is_set():
                self._run_final_verification_pass(course_queue)
            run_completed_normally = True
        finally:
            self.cleanup_stale_staging()
            self._persist_run_artifacts()
            if (
                run_completed_normally
                and not self._stop_event.is_set()
                and not self._had_scan_or_verify_error
                and hasattr(self.db, "clear_run_checkpoint")
            ):
                self.db.clear_run_checkpoint()
            self._record_run_telemetry(
                mode="download+complete" if self._download_videos else "auto-complete-only",
                started_at=run_started_iso,
                started_mono=run_started_mono,
                courses_processed=processed_courses,
                courses_cached_skipped=courses_cached_skipped,
                videos_completed=self.completed_count,
                readings_completed=self.readings_completed_count,
                items_failed=max(self.failed_count, len(self._failed_item_records)),
            )
            self._keep_awake_guard.release()
            self._emit_run_summary()
            self.current_course = "Idle"
            self.current_module = "Idle"
            self.current_lesson = "Idle"
            if self.on_finished:
                self.on_finished()

    def _run(
        self, course: DiscoveredCourse, modules: list[DiscoveredModule] | None = None
    ) -> None:
        self._course_no_download_streak = 0
        self._course_downloads_unavailable = False
        pending_imports: deque[_QueuedVideoImport] = deque()
        try:
            page = self.session.open_browser()
            if modules is None:
                self._emit(f"Discovering modules for: {course.title}")
                try:
                    modules = discover_course_modules(page, course.url)
                except Exception as exc:
                    self._emit(f"Failed to scan {course.title}: {exc}")
                    return
            if not modules:
                self._emit(f"No video lessons found for {course.title}.")
                return

            course_folder, mod_map = self._ensure_course_and_module_rows(course, modules)

            for mod in modules:
                if self._stop_event.is_set():
                    break
                mod_name = mod.name.strip()
                mod_id, mod_folder = mod_map[mod_name]
                self.current_module = mod_name
                retry_lessons: dict[str, DiscoveredLesson] = {}

                if self._can_use_turbo_tabs(page) and len(mod.lessons) >= 2:
                    self._run_module_with_turbo_tabs(
                        page, course, mod_name, course_folder, mod_id, mod_folder,
                        mod.lessons, pending_imports, retry_lessons,
                    )
                    seen_urls = set()
                else:
                    seen_urls = set()
                for idx, lesson in enumerate([] if (self._can_use_turbo_tabs(page) and len(mod.lessons) >= 2) else mod.lessons):
                    if idx >= 500:
                        self._emit("Reached max lesson scan limit (500) to prevent infinite loop.")
                        break
                    if lesson.url in seen_urls:
                        continue
                    seen_urls.add(lesson.url)

                    while self._pause_event.is_set() and not self._stop_event.is_set():
                        time.sleep(0.5)
                    if self._stop_event.is_set():
                        break

                    course_key = self._course_checkpoint_key(course)
                    if self._is_lesson_checkpointed(course_key, lesson.url):
                        self._completion_succeeded_urls.add(lesson.url)
                        self._clear_failed_item(lesson.url, reset_streak=False)
                        if lesson.is_video and not self._download_videos and self._auto_complete_videos:
                            self.video_lesson_count += 1
                            self.completed_count += 1
                        self._bump_course_progress("video" if lesson.is_video else "reading", True)
                        self._emit(f"Resumed checkpoint: skipping already completed lesson: {lesson.title}")
                        continue

                    if not lesson.is_video:
                        self._process_non_video_lesson_in_run(page, course, mod_name, lesson)
                        continue
                    if lesson.is_completed and not self._download_videos:
                        self._completion_succeeded_urls.add(lesson.url)
                        self._clear_failed_item(lesson.url, reset_streak=False)
                        self._emit(f"Already green-checked, skipping video: {lesson.title}")
                        continue
                    if not self._download_videos:
                        self._complete_video_only_lesson_in_run(page, course, mod_name, lesson)
                        continue
                    if self._handle_existing_or_offline_video(
                        page, course, mod_name, course_folder, mod_id, mod_folder, lesson
                    ):
                        continue
                    self._has_pending_downloads = bool(pending_imports)
                    if not self._queue_module_video_download(
                        page,
                        course,
                        mod_name,
                        course_folder,
                        mod_id,
                        mod_folder,
                        lesson,
                        pending_imports,
                        retry_lessons,
                    ):
                        break
                    self._has_pending_downloads = bool(pending_imports)

                while pending_imports:
                    queued = pending_imports.popleft()
                    self._has_pending_downloads = bool(pending_imports)
                    if not self._finish_queued_video_import(queued):
                        if queued.retry_after_finish_failure:
                            retry_lessons[queued.lesson.url] = queued.lesson
                        else:
                            self.failed_count += 1

                self._retry_module_missed_videos(
                    page, course, mod_name, course_folder, mod_id, mod_folder, retry_lessons
                )
                if not self._stop_event.is_set():
                    self._save_checkpoint_snapshot(
                        course_title=course.title,
                        course_url=course.url,
                        module_name=mod_name,
                        phase="courses",
                    )
        finally:
            while pending_imports and not self._stop_event.is_set():
                if not self._finish_queued_video_import(pending_imports.popleft()):
                    self.failed_count += 1
            self._has_pending_downloads = False
            self.current_lesson = "Idle"

    def _discover_modules_for_recheck(self, page: Page, course_url: str) -> list[DiscoveredModule]:
        return discover_course_modules(page, course_url)
