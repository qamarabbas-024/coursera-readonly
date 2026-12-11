"""4-tab parallel pipelining mixin for CourseraAutonomousAgent (3-4x faster real-browser runs)."""

from __future__ import annotations

import time
from collections import deque
from pathlib import Path
from typing import Any

from playwright.sync_api import Page

from app.browser.course_discovery import DiscoveredCourse, DiscoveredLesson
from app.browser.lesson_classifier import (
    is_completable_non_video,
    is_graded_or_quiz,
    item_type_from_href,
)
from app.browser.official_downloads import _QueuedVideoImport
from app.browser.pdf_exporter import export_lesson_to_pdf
from app.organizer import sanitize_filename

TURBO_BATCH_TABS = 4
TURBO_READONLY_TABS = 2


class TurboPipelineMixin:
    """Overlap Coursera SPA/SCORM/video page loads across parallel tabs per module."""

    def _can_use_turbo_tabs(self, page: Page) -> bool:
        # Read-only client mode uses 1 clean fast tab (zero background-tab skips or slow-net contention);
        # owner full download mode (start.bat) keeps 4-tab parallel turbo pipelining.
        if not self._download_videos:
            return False
        ctx = getattr(page, "context", None)
        return bool(ctx is not None and callable(getattr(ctx, "new_page", None)))

    def _run_module_with_turbo_tabs(
        self,
        page: Page,
        course: DiscoveredCourse,
        mod_name: str,
        course_folder: str,
        mod_id: int,
        mod_folder: str,
        lessons: list[DiscoveredLesson],
        pending_imports: deque[_QueuedVideoImport],
        retry_lessons: dict[str, DiscoveredLesson],
    ) -> None:
        course_key = self._course_checkpoint_key(course)
        dest_dir = self.library_root / course_folder / mod_folder
        if self._download_videos:
            dest_dir.mkdir(parents=True, exist_ok=True)

        work_items: list[DiscoveredLesson] = []
        seen_urls: set[str] = set()
        for idx, lesson in enumerate(lessons):
            if idx >= 500:
                self._emit("Reached max lesson scan limit (500) to prevent infinite loop.")
                break
            if lesson.url in seen_urls:
                continue
            seen_urls.add(lesson.url)

            if self._stop_event.is_set():
                break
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
                if is_graded_or_quiz(lesson.content_type, lesson.title, lesson.url):
                    self._process_non_video_lesson_in_run(page, course, mod_name, lesson)
                    continue
                if not (
                    self._auto_complete_videos
                    and is_completable_non_video(lesson.content_type, lesson.title, lesson.url)
                ):
                    self._process_non_video_lesson_in_run(page, course, mod_name, lesson)
                    continue
                itype = item_type_from_href(lesson.url)
                pdf_exists = (dest_dir / f"{sanitize_filename(lesson.title)}.pdf").exists()
                if lesson.is_completed and (
                    not self._download_videos
                    or itype not in ("ungradedwidget", "ungraded-widget", "supplement")
                    or pdf_exists
                ):
                    self._completion_succeeded_urls.add(lesson.url)
                    self._clear_failed_item(lesson.url, reset_streak=False)
                    self._mark_lesson_checkpointed(course, mod_name, lesson)
                    self._emit(f"Already green-checked, skipping reading/dialogue: {lesson.title}")
                    continue
                work_items.append(lesson)
                continue

            if lesson.is_completed and not self._download_videos:
                self._completion_succeeded_urls.add(lesson.url)
                self._clear_failed_item(lesson.url, reset_streak=False)
                self._mark_lesson_checkpointed(course, mod_name, lesson)
                self._emit(f"Already green-checked, skipping video: {lesson.title}")
                continue
            if self._download_videos and lesson.is_completed and self._handle_existing_or_offline_video(
                page, course, mod_name, course_folder, mod_id, mod_folder, lesson
            ):
                continue
            work_items.append(lesson)

        if not work_items or self._stop_event.is_set():
            return

        max_tabs = TURBO_BATCH_TABS if self._download_videos else TURBO_READONLY_TABS
        batch_size = min(max_tabs, len(work_items))
        ctx = page.context
        worker_tabs: list[Any] = []
        try:
            for _ in range(batch_size):
                worker_tabs.append(ctx.new_page())

            for start in range(0, len(work_items), batch_size):
                while self._pause_event.is_set() and not self._stop_event.is_set():
                    time.sleep(0.5)
                if self._stop_event.is_set():
                    break

                batch = work_items[start : start + batch_size]
                active_pairs: list[tuple[Any, DiscoveredLesson]] = []
                for tab, lesson in zip(worker_tabs, batch, strict=False):
                    if self._stop_event.is_set():
                        break
                    try:
                        tab.goto(lesson.url, wait_until="commit", timeout=30000)
                        active_pairs.append((tab, lesson))
                    except Exception as exc:
                        if "has been closed" in str(exc).lower():
                            self._stop_event.set()
                            break
                        self._emit(f"Turbo preload warning ({lesson.title}): {exc}")
                        active_pairs.append((page, lesson))

                for tab, lesson in active_pairs:
                    while self._pause_event.is_set() and not self._stop_event.is_set():
                        time.sleep(0.5)
                    if self._stop_event.is_set():
                        break
                    try:
                        if hasattr(tab, "bring_to_front"):
                            tab.bring_to_front()
                    except Exception:
                        pass
                    try:
                        tab.wait_for_load_state("domcontentloaded", timeout=20000)
                    except Exception:
                        pass

                    if not lesson.is_video:
                        self._handle_turbo_non_video(tab, course, mod_name, dest_dir, lesson)
                    elif not self._download_videos:
                        self._complete_video_only_lesson_in_run(tab, course, mod_name, lesson)
                    else:
                        if self._handle_existing_or_offline_video(
                            tab, course, mod_name, course_folder, mod_id, mod_folder, lesson
                        ):
                            continue
                        if not self._queue_module_video_download(
                            tab,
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
        finally:
            for tab in worker_tabs:
                try:
                    if not tab.is_closed():
                        tab.close()
                except Exception:
                    pass

    def _handle_turbo_non_video(
        self,
        tab: Page,
        course: DiscoveredCourse,
        mod_name: str,
        dest_dir: Path,
        lesson: DiscoveredLesson,
    ) -> None:
        itype = item_type_from_href(lesson.url)
        if self._download_videos and itype in ("ungradedwidget", "ungraded-widget"):
            pdf_path, attachments = export_lesson_to_pdf(tab, lesson.url, lesson.title, dest_dir)
            if pdf_path is not None:
                att_s = f" (+{len(attachments)} attachment)" if attachments else ""
                self._emit(f"Saved PDF: {pdf_path.name}{att_s}")
                if not lesson.is_completed:
                    self.readings_completed_count += 1
                    self._completion_succeeded_urls.add(lesson.url)
                    self._clear_failed_item(lesson.url)
                    self._bump_course_progress("reading", True)
                    self._mark_lesson_checkpointed(course, mod_name, lesson)
                return
        self._process_non_video_lesson_in_run(tab, course, mod_name, lesson)
