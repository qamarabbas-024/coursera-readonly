"""Agent checkpointing, failed-item tracking, circuit breaker, and run telemetry."""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from app.browser.course_discovery import (
    DiscoveredCourse,
    DiscoveredLesson,
    _extract_course_slug,
)
from app.browser.lesson_classifier import is_graded_or_quiz
from app.diagnostics import build_run_metrics, export_run_metrics_json
from app.runtime_helpers import export_pending_manual_report, format_eta


class AgentStateMixin:
    """Mixin managing agent state, checkpoints, circuit breaker, stats, and telemetry."""

    def _record_failed_item(
        self, course: DiscoveredCourse, module_name: str, lesson: DiscoveredLesson
    ) -> None:
        if lesson.url in getattr(self, "_locked_item_urls", set()):
            self._pending_manual_items.append((module_name, f"{lesson.title} (Locked)"))
            self._pending_manual_records.append(
                {
                    "course_title": course.title,
                    "module_name": module_name,
                    "title": f"{lesson.title} (Locked)",
                    "content_type": "locked",
                    "url": lesson.url,
                }
            )
            return
        self._completion_failed_urls.add(lesson.url)
        self._failed_item_records[lesson.url] = {
            "url": lesson.url,
            "title": lesson.title,
            "course_title": course.title,
            "course_url": course.url,
            "module_name": module_name,
            "is_video": bool(lesson.is_video),
            "content_type": lesson.content_type,
        }
        self._consecutive_failures += 1
        if self._consecutive_failures >= self._circuit_breaker_threshold:
            self._trip_circuit_breaker(course.title)

    def _clear_failed_item(self, url: str, reset_streak: bool = True) -> None:
        self._completion_failed_urls.discard(url)
        self._failed_item_records.pop(url, None)
        if reset_streak:
            self._consecutive_failures = 0

    def _trip_circuit_breaker(
        self, context_label: str, *, skip_nav: bool = False
    ) -> None:
        """Isolate repeated failures: check connectivity, cool down, and reset browser page state."""
        self._circuit_breaker_trips += 1
        self._emit(
            f"Circuit breaker tripped (#{self._circuit_breaker_trips}) after "
            f"{self._consecutive_failures} consecutive failures in '{context_label}'; "
            "verifying connectivity and resetting page state..."
        )
        try:
            if not self._check_internet(timeout=2.0):
                self._emit(
                    "Circuit breaker detected offline state; pausing safely until internet recovers."
                )
                self._pause_event.set()
                self._consecutive_failures = 0
                return
            if skip_nav or getattr(self, "_has_pending_downloads", False):
                self._emit(
                    "Circuit breaker: active downloads in progress; keeping current tab open."
                )
                self._consecutive_failures = 0
                return
            page = self.session.open_browser()
            if hasattr(page, "goto"):
                page.goto(
                    "https://www.coursera.org/my-learning",
                    wait_until="domcontentloaded",
                    timeout=30000,
                )
            self._consecutive_failures = 0
        except Exception as exc:
            if "has been closed" in str(exc).lower():
                self._emit(
                    "Circuit breaker: browser window was closed; stopping cleanly with checkpoint saved."
                )
                self._stop_event.set()
            else:
                self._emit(f"Circuit breaker recovery warning: {exc}")
                self._consecutive_failures = 0

    @staticmethod
    def _course_checkpoint_key(course: DiscoveredCourse) -> str:
        return (_extract_course_slug(course.url) or course.url).strip().lower()

    @staticmethod
    def _lesson_checkpoint_key(url: str) -> str:
        raw = str(url or "").strip()
        if not raw:
            return ""
        parts = [p for p in urlsplit(raw).path.split("/") if p]
        if len(parts) >= 4 and parts[0].lower() == "learn":
            return f"/{parts[2]}/{parts[3]}"
        if (
            len(parts) >= 6
            and parts[0].lower() in {"programs", "organizations"}
            and parts[2].lower() == "learn"
        ):
            return f"/{parts[4]}/{parts[5]}"
        return raw.split("?")[0].rstrip("/")

    def _is_lesson_checkpointed(self, course_key: str, lesson_url: str) -> bool:
        bucket = self._resumed_completed_urls.get(course_key, set())
        if not bucket:
            return False
        if lesson_url in bucket:
            return True
        norm_target = self._lesson_checkpoint_key(lesson_url)
        if not norm_target:
            return False
        return any(self._lesson_checkpoint_key(u) == norm_target for u in bucket)

    def _hydrate_checkpoint_state(self) -> dict[str, Any] | None:
        if not hasattr(self.db, "load_run_checkpoint"):
            return None
        ckpt = self.db.load_run_checkpoint()
        if not isinstance(ckpt, dict):
            return None
        done_courses = ckpt.get("completed_course_keys")
        if isinstance(done_courses, list):
            self._resumed_completed_course_keys.update(
                str(k).strip().lower() for k in done_courses if k
            )
        verified_courses = ckpt.get("verified_course_keys")
        if isinstance(verified_courses, list):
            self._resumed_verified_course_keys.update(
                str(k).strip().lower() for k in verified_courses if k
            )
        raw_urls = ckpt.get("completed_lesson_urls")
        if isinstance(raw_urls, dict):
            for c_key, urls in raw_urls.items():
                if isinstance(urls, list):
                    bucket = self._resumed_completed_urls.setdefault(
                        str(c_key).strip().lower(), set()
                    )
                    bucket.update(str(u) for u in urls if u)
        return ckpt

    def _save_checkpoint_snapshot(
        self,
        *,
        course_title: str = "",
        course_url: str = "",
        module_name: str = "",
        lesson_title: str = "",
        lesson_url: str = "",
        phase: str = "courses",
    ) -> None:
        if not hasattr(self.db, "save_run_checkpoint"):
            return
        payload = {
            "version": 2,
            "phase": phase,
            "auto_complete_videos": self._auto_complete_videos,
            "download_videos": self._download_videos,
            "auto_enroll": self._auto_enroll,
            "final_verify": self._final_verify,
            "course_queue": [
                {
                    "title": c.title,
                    "url": c.url,
                    "is_completed": bool(getattr(c, "is_completed", False)),
                    "specialization_title": str(getattr(c, "specialization_title", "") or ""),
                }
                for c in self._checkpoint_course_queue
            ],
            "completed_course_keys": sorted(self._resumed_completed_course_keys),
            "verified_course_keys": sorted(self._resumed_verified_course_keys),
            "completed_lesson_urls": {
                k: sorted(v) for k, v in self._resumed_completed_urls.items() if v
            },
            "course_title": course_title,
            "course_url": course_url,
            "module_name": module_name,
            "lesson_title": lesson_title,
            "lesson_url": lesson_url,
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        try:
            self.db.save_run_checkpoint(payload)
        except Exception:
            pass

    def _mark_lesson_checkpointed(
        self, course: DiscoveredCourse, module_name: str, lesson: DiscoveredLesson
    ) -> None:
        course_key = self._course_checkpoint_key(course)
        if course_key and lesson.url:
            self._resumed_completed_urls.setdefault(course_key, set()).add(lesson.url)
        if not self._stop_event.is_set():
            self._save_checkpoint_snapshot(
                course_title=course.title,
                course_url=course.url,
                module_name=module_name,
                lesson_title=lesson.title,
                lesson_url=lesson.url,
                phase="courses",
            )

    def _emit_course_stats(
        self, status: str | None = None, *, eta_override: str | None = None
    ) -> None:
        if not self._course_stats:
            return
        if status is not None:
            self._course_stats["status"] = status
        if self.on_course_stats is None:
            return
        stats = self._course_stats
        elapsed = time.monotonic() - float(stats.get("started_at") or time.monotonic())
        eta_text = (
            eta_override
            if eta_override is not None
            else format_eta(
                elapsed,
                int(stats.get("processed_now", 0)),
                int(stats.get("remaining_now", 0)),
            )
        )
        self.on_course_stats(
            {
                "course_title": stats.get("course_title", self.current_course),
                "status": stats.get("status", "Running"),
                "videos_done": int(stats.get("videos_done", 0)),
                "videos_total": int(stats.get("videos_total", 0)),
                "readings_done": int(stats.get("readings_done", 0)),
                "readings_total": int(stats.get("readings_total", 0)),
                "manual_left": int(stats.get("manual_left", 0)),
                "eta_text": eta_text,
            }
        )

    def _bump_course_progress(self, kind: str, succeeded: bool) -> None:
        if not self._course_stats:
            return
        self._course_stats["processed_now"] = int(self._course_stats.get("processed_now", 0)) + 1
        self._course_stats["remaining_now"] = max(
            0, int(self._course_stats.get("remaining_now", 0)) - 1
        )
        if succeeded:
            if kind == "video":
                total = int(self._course_stats.get("videos_total", 0))
                cur = int(self._course_stats.get("videos_done", 0))
                self._course_stats["videos_done"] = min(total, cur + 1) if total else cur + 1
            elif kind == "reading":
                total = int(self._course_stats.get("readings_total", 0))
                cur = int(self._course_stats.get("readings_done", 0))
                self._course_stats["readings_done"] = min(total, cur + 1) if total else cur + 1
        self._emit_course_stats()

    def _persist_run_artifacts(self) -> None:
        visited = self._visited_course_titles
        if hasattr(self.db, "load_failed_items") and hasattr(self.db, "save_failed_items"):
            merged_failed: dict[str, dict[str, Any]] = {}
            for item in self.db.load_failed_items():
                url = str(item.get("url") or "")
                c_title = str(item.get("course_title") or "")
                if not url or url in self._completion_succeeded_urls or c_title in visited:
                    continue
                merged_failed[url] = item
            for url, item in self._failed_item_records.items():
                if url not in self._completion_succeeded_urls:
                    merged_failed[url] = item
            self.db.save_failed_items(list(merged_failed.values()))

        if (
            hasattr(self.db, "load_pending_manual_items")
            and hasattr(self.db, "save_pending_manual_items")
        ):
            preserved = [
                item
                for item in self.db.load_pending_manual_items()
                if str(item.get("course_title") or "") not in visited
            ]
            combined = preserved + list(self._pending_manual_records)
            deduped: list[dict[str, Any]] = []
            seen_keys: set[str] = set()
            for item in combined:
                key = (
                    str(item.get("url") or "")
                    or f"{item.get('course_title', '')}|{item.get('module_name', '')}|{item.get('title', '')}"
                ).casefold()
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                deduped.append(item)
            self.db.save_pending_manual_items(deduped)
            if deduped:
                try:
                    html_path, _ = export_pending_manual_report(deduped, self.report_dir)
                    self._emit(
                        f"Updated pending manual quizzes checklist ({len(deduped)} item(s)): {html_path}"
                    )
                except Exception as exc:
                    self._emit(f"Could not export pending manual quizzes report: {exc}")

    def _record_run_telemetry(
        self,
        *,
        mode: str,
        started_at: str,
        started_mono: float,
        courses_processed: int,
        courses_cached_skipped: int,
        videos_completed: int,
        readings_completed: int,
        items_failed: int,
    ) -> None:
        """Persist structured run metrics to SQLite and reports/run_metrics.json."""
        try:
            entry = build_run_metrics(
                mode=mode,
                started_at=started_at,
                finished_at=datetime.now().isoformat(timespec="seconds"),
                duration_seconds=max(0.0, time.monotonic() - started_mono),
                courses_processed=courses_processed,
                courses_cached_skipped=courses_cached_skipped,
                videos_completed=videos_completed,
                readings_completed=readings_completed,
                items_failed=items_failed,
                manual_quizzes_found=len(self._pending_manual_records),
                stopped_early=self._stop_event.is_set(),
            )
            if hasattr(self.db, "append_run_history"):
                history = self.db.append_run_history(entry)
                export_run_metrics_json(history, self.report_dir)
        except Exception as exc:
            self._emit(f"Warning: could not record run telemetry: {exc}")

    def _set_course_stats(
        self,
        course_title: str,
        status: str,
        *,
        videos_done: int = 0,
        videos_total: int = 0,
        readings_done: int = 0,
        readings_total: int = 0,
        manual_left: int = 0,
        remaining_now: int = 0,
    ) -> None:
        self._course_stats = {
            "course_title": course_title,
            "status": status,
            "videos_done": videos_done,
            "videos_total": videos_total,
            "readings_done": readings_done,
            "readings_total": readings_total,
            "manual_left": manual_left,
            "started_at": time.monotonic(),
            "processed_now": 0,
            "remaining_now": remaining_now,
        }

    def _current_completion_mode(self) -> str:
        return "download+complete" if self._download_videos else "auto-complete-only"

    def _is_course_completed_cached_for_mode(self, slug: str | None) -> bool:
        if not slug or not hasattr(self.db, "is_course_completed_cached"):
            return False
        mode = self._current_completion_mode()
        try:
            return bool(self.db.is_course_completed_cached(slug, mode=mode))
        except TypeError:
            return bool(self.db.is_course_completed_cached(slug))

    def _record_completed_course_history(self, course: DiscoveredCourse, slug: str) -> None:
        """Persist completed course in SQLite cache and append to reports/completed_courses_history.csv."""
        mode = self._current_completion_mode()
        if hasattr(self.db, "mark_course_completed_cache"):
            try:
                self.db.mark_course_completed_cache(slug, mode=mode)
            except TypeError:
                self.db.mark_course_completed_cache(slug)
        try:
            self.report_dir.mkdir(parents=True, exist_ok=True)
            history_csv = self.report_dir / "completed_courses_history.csv"
            write_header = not history_csv.exists()
            safe_title = course.title.replace("\r", " ").replace("\n", " ").strip()
            if safe_title and safe_title[0] in ("=", "+", "-", "@", "\t"):
                safe_title = "'" + safe_title
            with history_csv.open("a", encoding="utf-8-sig", newline="") as fh:
                import csv as _csv

                writer = _csv.writer(fh)
                if write_header:
                    writer.writerow(["completed_at", "course_title", "slug", "mode", "url"])
                writer.writerow(
                    [datetime.now().isoformat(timespec="seconds"), safe_title, slug, mode, course.url]
                )
        except Exception:
            pass

    def _skip_completed_course_if_cached(
        self, course: DiscoveredCourse, slug: str | None, course_key: str
    ) -> bool:
        if course_key in self._resumed_completed_course_keys:
            self._set_course_stats(course.title, "Resumed (Done)")
            self._emit_course_stats(status="Resumed (Done)", eta_override="0s")
            self._emit(
                f"Resumed checkpoint: skipping already completed course: {course.title}"
            )
            return True
        is_db_cached = self._is_course_completed_cached_for_mode(slug)
        if is_db_cached or (
            not self._download_videos and getattr(course, "is_completed", False)
        ):
            if not is_db_cached and slug and getattr(course, "is_completed", False):
                self._record_completed_course_history(course, slug)
            self._set_course_stats(course.title, "Cached 100%")
            self._emit_course_stats(status="Cached 100%", eta_override="0s")
            self._emit(f"Already 100% completed, skipping course scan: {course.title}")
            return True
        return False

    def _precache_completed_tab_courses(self, page: Any) -> set[str]:
        """Visit My Learning COMPLETED tab once and persist already-finished courses in SQLite."""
        from app.browser.course_discovery import collect_completed_tab_courses

        cached_slugs: set[str] = set()
        for done_course in collect_completed_tab_courses(page):
            slug = _extract_course_slug(done_course.url)
            if not slug:
                continue
            low = slug.lower()
            cached_slugs.add(low)
            if not self._is_course_completed_cached_for_mode(slug):
                self._record_completed_course_history(done_course, slug)
        return cached_slugs

    def _fast_cache_if_zero_remaining_readonly(
        self,
        course: DiscoveredCourse,
        slug: str | None,
        course_key: str,
        incomplete_videos: int,
        incomplete_readings: int,
        videos_total: int,
        readings_total: int,
        manual_left: int,
    ) -> bool:
        """In Read-Only mode, immediately cache & skip courses whose videos and readings are all green."""
        if (
            self._download_videos
            or incomplete_videos > 0
            or incomplete_readings > 0
            or (videos_total == 0 and readings_total == 0)
            or self._stop_event.is_set()
        ):
            return False
        self._set_course_stats(
            course.title,
            "Cached 100%",
            videos_done=videos_total,
            videos_total=videos_total,
            readings_done=readings_total,
            readings_total=readings_total,
            manual_left=manual_left,
            remaining_now=0,
        )
        self._emit_course_stats(status="Cached 100%", eta_override="0s")
        if slug:
            self._record_completed_course_history(course, slug)
        if course_key:
            self._resumed_completed_course_keys.add(course_key)
        self._emit(
            f"All videos & readings already green-checked in {course.title}; cached in DB to skip future scans."
        )
        return True

    def _log_checkpoint_banner(self, prev_ckpt: dict[str, Any] | None) -> None:
        if not prev_ckpt:
            return
        loc = " > ".join(
            part
            for part in (
                str(prev_ckpt.get("course_title") or "").strip(),
                str(prev_ckpt.get("module_name") or "").strip(),
                str(prev_ckpt.get("lesson_title") or "").strip(),
            )
            if part
        )
        self._emit(
            f"Found previous checkpoint ({loc or 'saved queue'}); "
            "resuming from last saved position without re-checking completed items."
        )

    def _emit_run_summary(self) -> None:
        if self._download_videos:
            self._emit(
                "Run summary: "
                f"{self.completed_count}/{self.video_lesson_count} video lesson(s) downloaded and imported; "
                f"{self.failed_count} download(s) unavailable or failed; "
                f"{self.non_video_skipped_count} non-video lesson(s) skipped."
            )
        else:
            self._emit(
                "Run summary: "
                f"{self.completed_count}/{self.video_lesson_count} video lesson(s) completed; "
                f"{self.failed_count} video(s) failed; "
                f"{self.non_video_skipped_count} graded/non-completable item(s) skipped."
            )

    def _execute_retry_failed_items(self, failed_items: list[dict[str, Any]]) -> None:
        retry_started_iso = datetime.now().isoformat(timespec="seconds")
        retry_started_mono = time.monotonic()
        retry_videos_ok = 0
        retry_readings_ok = 0
        if self._keep_awake and self._keep_awake_guard.acquire():
            self._emit("Keep-awake active: PC sleep prevented during retry run.")
        still_failed: list[dict[str, Any]] = []
        try:
            page = self.session.open_browser()
            self._emit(f"Retrying {len(failed_items)} previously failed item(s) without rescanning...")
            for idx, item in enumerate(failed_items):
                while self._pause_event.is_set() and not self._stop_event.is_set():
                    time.sleep(0.5)
                if self._stop_event.is_set():
                    still_failed.extend(failed_items[idx:])
                    break
                url = str(item.get("url") or "")
                title = str(item.get("title") or "Lesson")
                content_type = str(item.get("content_type") or "")
                is_video = bool(item.get("is_video"))
                if not url or is_graded_or_quiz(content_type, title, url):
                    self._emit(f"Skipped graded/invalid item in retry queue: {title}")
                    continue

                self.current_course = str(item.get("course_title") or "Retry Queue")
                self.current_module = str(item.get("module_name") or "Retry")
                self.current_lesson = title
                try:
                    ok = (
                        self._complete_video_lesson(page, url, title)
                        if is_video
                        else self._complete_reading_or_dialogue(page, url, title)
                    )
                except Exception as exc:
                    if "has been closed" in str(exc).lower():
                        self._emit("Browser closed during retry run; remaining items kept for next retry.")
                        still_failed.extend(failed_items[idx:])
                        self._stop_event.set()
                        break
                    ok = False
                if ok:
                    self.completed_count += 1
                    if is_video:
                        retry_videos_ok += 1
                    else:
                        retry_readings_ok += 1
                else:
                    self.failed_count += 1
                    still_failed.append(item)
        finally:
            if hasattr(self.db, "save_failed_items") and hasattr(self.db, "clear_failed_items"):
                if still_failed:
                    self.db.save_failed_items(still_failed)
                else:
                    self.db.clear_failed_items()
            self._record_run_telemetry(
                mode="retry-failed",
                started_at=retry_started_iso,
                started_mono=retry_started_mono,
                courses_processed=0,
                courses_cached_skipped=0,
                videos_completed=retry_videos_ok,
                readings_completed=retry_readings_ok,
                items_failed=len(still_failed),
            )
            self._keep_awake_guard.release()
            self._emit(
                f"Retry failed summary: {self.completed_count} recovered, "
                f"{len(still_failed)} still remaining."
            )
            self.current_course = "Idle"
            self.current_module = "Idle"
            self.current_lesson = "Idle"
            if self.on_finished:
                self.on_finished()
