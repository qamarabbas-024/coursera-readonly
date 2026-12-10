"""Library verification, disk reconciliation, import finishing, and specialization cache."""

from __future__ import annotations

import hashlib
import re
import shutil
import time
from pathlib import Path
from typing import Any

from playwright.sync_api import Page

from app.browser.course_discovery import (
    DiscoveredCourse,
    DiscoveredLesson,
    DiscoveredModule,
    _extract_course_slug,
)
from app.browser.official_downloads import _QueuedVideoImport
from app.database import sanitize_filename


class LibraryAuditMixin:
    """Mixin handling library reconciliation, queued video imports, and video verification."""

    def _finish_queued_video_import(self, queued: _QueuedVideoImport) -> bool:
        try:
            dl_page = getattr(queued.download, "page", None)
            if dl_page is not None and hasattr(dl_page, "evaluate"):
                try:
                    dl_page.evaluate(
                        "() => document.querySelectorAll('video').forEach(v => { v.muted = true; v.pause(); })"
                    )
                except Exception:
                    pass
            result = self._complete_official_lesson_download(queued.download)
        except Exception as exc:
            self._emit(f"Error finishing '{queued.download.title}': {exc}")
            return False
        if not result.files:
            self._emit(f"{queued.download.title}: {result.message}")
            queued.retry_after_finish_failure = result.retryable
            return False

        queued.retry_after_finish_failure = False
        try:
            if queued.duplicate_handling == "repair_invalid":
                existing = self._find_existing_lesson(
                    queued.module_id, queued.lesson
                )
                video_file = next(
                    (
                        path
                        for path in result.files
                        if path.suffix.casefold() == ".mp4"
                    ),
                    None,
                )
                probe = result.video_probe
                if existing is not None and video_file is not None and probe and probe.is_valid:
                    destination = Path(existing["video_path"])
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(video_file, destination)
                    file_size = destination.stat().st_size
                    self.db.update_lesson_media(
                        lesson_id=existing["id"],
                        resolution=probe.resolution,
                        width=probe.width,
                        height=probe.height,
                        duration_seconds=probe.duration_seconds,
                        file_size_bytes=file_size,
                        file_hash=self._compute_sha256(destination),
                        status=probe.status,
                    )
                    for staged_file in result.files:
                        try:
                            staged_file.unlink(missing_ok=True)
                        except OSError:
                            pass
                    if hasattr(self.db, "record_offline_video"):
                        self.db.record_offline_video(
                            Path(queued.course_folder).name,
                            queued.lesson.title,
                            str(destination),
                            file_size,
                        )
                    self._verified_this_run.add(
                        (queued.module_id, queued.lesson.url)
                    )
                    if queued.course is not None and hasattr(self, "_mark_lesson_checkpointed"):
                        self._mark_lesson_checkpointed(
                            queued.course,
                            queued.module_name or queued.module_folder,
                            queued.lesson,
                        )
                    self.completed_count += 1
                    self._emit(
                        f"{queued.download.title}: repaired its existing library record "
                        f"with a verified download ({probe.resolution})."
                    )
                    return True

            self._import_files_to_module(
                db=self.db,
                library_root=self.library_root,
                course_folder=queued.course_folder,
                module_id=queued.module_id,
                module_folder=queued.module_folder,
                file_paths=result.files,
                video_probes=(
                    {str(result.files[0].resolve()): result.video_probe}
                    if result.video_probe
                    else None
                ),
                duplicate_handling=(
                    queued.duplicate_handling
                    or self.db.get_setting("duplicate_handling", "skip")
                ),
                move_files=True,
            )
            if result.video_probe is not None and result.video_probe.is_valid:
                self._verified_this_run.add(
                    (queued.module_id, queued.lesson.url)
                )
            if (
                queued.course is not None
                and hasattr(self, "_mark_lesson_checkpointed")
                and (result.video_probe is None or result.video_probe.is_valid)
            ):
                self._mark_lesson_checkpointed(
                    queued.course,
                    queued.module_name or queued.module_folder,
                    queued.lesson,
                )
            self.completed_count += 1
            self._emit(f"{queued.download.title}: {result.message}")
            return True
        except Exception as exc:
            self._emit(f"Error importing '{queued.download.title}': {exc}")
            return False

    def _audit_course_videos(
        self, course: DiscoveredCourse, modules: list[DiscoveredModule]
    ) -> None:
        """Verify every scanned video after a course and retry missing/corrupt files once."""
        if not self._download_videos:
            return
        if getattr(self, "_course_downloads_unavailable", False):
            self._emit(
                f"Course check skipped for {course.title}: course does not offer official video downloads."
            )
            return
        existing_courses = {item["name"].strip(): item for item in self.db.list_courses()}
        course_record = existing_courses.get(course.title.strip())
        if course_record is None:
            return

        spec_title = str(getattr(course, "specialization_title", "") or "").strip()
        base_course_folder = course_record["folder_name"]
        course_folder = (
            str(Path(sanitize_filename(spec_title)) / base_course_folder)
            if spec_title
            else base_course_folder
        )
        module_records = {
            module["name"].strip(): module
            for module in self.db.list_modules(course_record["id"])
        }
        try:
            page = self.session.open_browser()
        except Exception as exc:
            self._emit(
                f"Course check could not open the Coursera page for {course.title}: {exc}"
            )
            return
        for module in modules:
            module_record = module_records.get(module.name.strip())
            if module_record is None:
                continue
            module_id = module_record["id"]
            checked_urls: set[str] = set()
            for lesson in module.lessons:
                if self._stop_event.is_set():
                    return
                if not lesson.is_video or lesson.url in checked_urls:
                    continue
                checked_urls.add(lesson.url)
                if lesson.is_completed:
                    continue
                if lesson.url in getattr(self, "_download_unavailable_urls", set()):
                    self._emit(
                        f"Course check skipped {lesson.title}: no official video download available."
                    )
                    continue
                if (module_id, lesson.url) in self._verified_this_run:
                    continue
                imported = self._find_existing_lesson(module_id, lesson)
                if imported is None and hasattr(self.db, "is_video_in_offline_registry"):
                    if self.db.is_video_in_offline_registry(course.title, lesson.title) is not None:
                        continue
                video_path = Path(imported["video_path"]) if imported else None
                if imported is not None and video_path is not None and not video_path.is_file():
                    if video_path.drive and not Path(f"{video_path.drive}\\").exists():
                        self._emit(
                            f"Course check skipped '{lesson.title}': external drive {video_path.drive} is disconnected."
                        )
                        continue
                    has_disconnected_extra_drive = any(
                        not r.exists()
                        for r in self.extra_library_roots
                    )
                    if has_disconnected_extra_drive and imported.get("status") in ("OK", "Verified"):
                        self._emit(
                            f"Course check skipped '{lesson.title}': already verified in DB "
                            "while an external library drive is disconnected."
                        )
                        continue
                    if hasattr(self.db, "is_video_in_offline_registry"):
                        reg_hit = self.db.is_video_in_offline_registry(course.title, lesson.title)
                        if reg_hit is not None:
                            reg_path = Path(str(reg_hit.get("source_path") or ""))
                            if (reg_path.drive and not Path(f"{reg_path.drive}\\").exists()) or (
                                has_disconnected_extra_drive
                            ):
                                self._emit(
                                    f"Course check skipped '{lesson.title}': already archived in offline registry "
                                    "while external drive is disconnected."
                                )
                                continue
                if imported is not None and (video_path is None or not video_path.is_file()):
                    relocated = self._find_existing_disk_video(
                        course_folder, module_record["folder_name"], lesson
                    )
                    if relocated is not None:
                        try:
                            relocated_probe = self._probe_video(relocated, full_decode=True)
                        except Exception:
                            relocated_probe = None
                        if relocated_probe is not None and relocated_probe.is_valid:
                            self.db.update_lesson_video_path(imported["id"], str(relocated))
                            self.db.update_lesson_media(
                                lesson_id=imported["id"],
                                resolution=relocated_probe.resolution,
                                width=relocated_probe.width,
                                height=relocated_probe.height,
                                duration_seconds=relocated_probe.duration_seconds,
                                file_size_bytes=relocated.stat().st_size,
                                file_hash=self._compute_sha256(relocated),
                                status=relocated_probe.status,
                            )
                            self._verified_this_run.add((module_id, lesson.url))
                            self._emit(
                                f"Course check relinked existing video: {lesson.title} -> {relocated}"
                            )
                            continue
                if (
                    imported is not None
                    and video_path is not None
                    and self._is_saved_video_verified(
                        module_id, lesson, imported, video_path
                    )
                ):
                    self._emit(
                        f"Course check verified: {lesson.title} matches its "
                        "previously decoded library file."
                    )
                    continue
                probe_error: str | None = None
                try:
                    probe = (
                        self._probe_video(video_path, full_decode=True)
                        if video_path is not None
                        else None
                    )
                except Exception as exc:
                    probe = None
                    probe_error = f"{type(exc).__name__}: {exc}"
                if probe is not None and probe.is_valid:
                    self._emit(f"Course check verified: {lesson.title} is playable.")
                    continue

                issue = (
                    probe.error or probe.status
                    if probe is not None
                    else probe_error or "no imported video record"
                )
                self._emit(
                    f"Course check found {lesson.title} is missing or not playable "
                    f"({issue}); retrying the official download once."
                )
                self.video_lesson_count += 1
                self.current_course = course.title
                self.current_module = module.name
                self.current_lesson = lesson.title
                try:
                    result = self._start_official_lesson_download(
                        page, lesson.url, lesson.title, _attempt=1
                    )
                except Exception as exc:
                    self.failed_count += 1
                    self._emit(
                        f"Course check retry failed for {lesson.title}: "
                        f"{type(exc).__name__}: {exc}"
                    )
                    continue
                if result.pending_download is None:
                    self.failed_count += 1
                    self._emit(
                        f"Course check retry unavailable for {lesson.title}: {result.message}"
                    )
                    if result.fatal:
                        self._stop_event.set()
                        return
                    continue

                queued = _QueuedVideoImport(
                    download=result.pending_download,
                    course_folder=course_folder,
                    module_id=module_id,
                    module_folder=module_record["folder_name"],
                    lesson=lesson,
                    duplicate_handling="repair_invalid",
                )
                if not self._finish_queued_video_import(queued):
                    self.failed_count += 1
                    continue
                repaired = self._find_existing_lesson(module_id, lesson)
                try:
                    repaired_probe = (
                        self._probe_video(Path(repaired["video_path"]), full_decode=True)
                        if repaired is not None
                        else None
                    )
                except Exception as exc:
                    repaired_probe = None
                    probe_error = f"{type(exc).__name__}: {exc}"
                else:
                    probe_error = "no playable imported video record"
                if repaired_probe is None or not repaired_probe.is_valid:
                    self.failed_count += 1
                    detail = (
                        repaired_probe.error or repaired_probe.status
                        if repaired_probe is not None
                        else probe_error
                    )
                    self._emit(
                        f"Course check retry did not produce a playable imported file "
                        f"for {lesson.title}: {detail}"
                    )

    def _find_existing_lesson(
        self, module_id: int, lesson: DiscoveredLesson
    ) -> dict[str, Any] | None:
        clean_title = sanitize_filename(lesson.title)
        lesson_key = hashlib.sha256(lesson.url.encode("utf-8")).hexdigest()[:12]
        for title in (
            lesson.title,
            clean_title,
            f"{clean_title}_{lesson_key}",
        ):
            record = self.db.find_by_title_in_module(module_id, title)
            if record is not None:
                return record
        return None

    def _is_saved_video_verified(
        self,
        module_id: int,
        lesson: DiscoveredLesson,
        imported: dict[str, Any],
        video_path: Path,
    ) -> bool:
        try:
            if not video_path.is_file():
                return False
            file_size = video_path.stat().st_size
            if file_size != int(imported.get("file_size_bytes") or 0):
                return False
            if (module_id, lesson.url) in self._verified_this_run:
                return True
            file_hash = str(imported.get("file_hash") or "")
            if str(imported.get("status", "")).casefold() != "verified" or not file_hash:
                return False
            return self._compute_sha256(video_path) == file_hash
        except OSError as exc:
            self._emit(
                f"Could not quickly verify the saved video {video_path.name}: {exc}"
            )
            return False

    def _find_existing_disk_video(
        self,
        course_folder: str,
        module_folder: str,
        lesson: DiscoveredLesson,
    ) -> Path | None:
        """Search library_root and extra_library_roots for an existing matching MP4."""
        clean_title = sanitize_filename(lesson.title)
        lesson_key = hashlib.sha256(lesson.url.encode("utf-8")).hexdigest()[:12]
        possible_titles = {
            clean_title.casefold(),
            f"{clean_title}_{lesson_key}".casefold(),
        }

        roots: list[Path] = []
        seen_roots: set[Path] = set()
        for root in (self.library_root, *self.extra_library_roots):
            resolved = root.resolve() if root.exists() else root
            if resolved not in seen_roots:
                seen_roots.add(resolved)
                roots.append(root)

        cf_parts = Path(course_folder).parts
        module_candidates: list[Path] = []
        seen_dirs: set[Path] = set()
        for root in roots:
            raw_candidates = [root / course_folder / module_folder]
            if len(cf_parts) == 2:
                raw_candidates.append(root / cf_parts[-1] / module_folder)
            elif len(cf_parts) == 1 and root.is_dir():
                try:
                    for sub in sorted(root.iterdir(), key=lambda p: p.name.casefold()):
                        if sub.is_dir():
                            raw_candidates.append(sub / cf_parts[0] / module_folder)
                except OSError:
                    pass
            for cand in raw_candidates:
                if cand not in seen_dirs:
                    seen_dirs.add(cand)
                    module_candidates.append(cand)

        for module_path in module_candidates:
            if not module_path.is_dir():
                continue
            try:
                video_paths = sorted(
                    (
                        path
                        for path in module_path.iterdir()
                        if path.is_file() and path.suffix.casefold() == ".mp4"
                    ),
                    key=lambda path: path.name.casefold(),
                )
            except OSError:
                continue
            for video_path in video_paths:
                filename_title = re.sub(r"^\d+\s*-\s*", "", video_path.stem).strip()
                stripped_hash = re.sub(
                    r"_[0-9a-f]{8,16}$", "", filename_title, flags=re.IGNORECASE
                ).strip()
                if (
                    filename_title.casefold() in possible_titles
                    or stripped_hash.casefold() in possible_titles
                ):
                    return video_path
        return None

    def _adopt_existing_library_video(
        self,
        course_folder: str,
        module_folder: str,
        module_id: int,
        lesson: DiscoveredLesson,
    ) -> bool:
        clean_title = sanitize_filename(lesson.title)
        video_path = self._find_existing_disk_video(
            course_folder, module_folder, lesson
        )
        if video_path is None:
            return False
        try:
            probe = self._probe_video(video_path, full_decode=True)
        except Exception as exc:
            self._emit(
                f"Could not verify existing {lesson.title} in the library: {exc}"
            )
            return False
        if not probe.is_valid:
            self._emit(
                f"Existing library copy of {lesson.title} is not playable "
                f"({probe.error or probe.status}); it will be retried."
            )
            return False

        file_size = video_path.stat().st_size
        self.db.add_lesson(
            module_id=module_id,
            lesson_number=self.db.get_next_lesson_number(module_id),
            title=clean_title,
            video_path=str(video_path),
            subtitle_path=None,
            transcript_path=None,
            resolution=probe.resolution,
            file_size_bytes=file_size,
            file_hash=self._compute_sha256(video_path),
            status=probe.status,
            width=probe.width,
            height=probe.height,
            duration_seconds=probe.duration_seconds,
        )
        if hasattr(self.db, "record_offline_video"):
            self.db.record_offline_video(
                Path(course_folder).name,
                lesson.title,
                str(video_path),
                file_size,
            )
        self._verified_this_run.add((module_id, lesson.url))
        self._emit(
            f"Already in library and verified: {lesson.title}; "
            "registered it without downloading again."
        )
        return True

    def _collect_cached_or_live_spec_courses(
        self, page: Page, spec_url: str
    ) -> list[DiscoveredCourse]:
        cached_entries = (
            self.db.load_specialization_cache(spec_url)
            if hasattr(self.db, "load_specialization_cache")
            else None
        )
        if cached_entries is not None:
            return [
                DiscoveredCourse(
                    title=str(entry.get("title") or ""),
                    url=str(entry.get("url") or ""),
                    specialization_title=str(entry.get("specialization_title") or ""),
                )
                for entry in cached_entries
                if entry.get("title") and entry.get("url")
            ]
        try:
            spec_courses = self._discover_specialization_courses(page, spec_url)
        except Exception as exc:
            self._emit(f"Could not inspect specialization {spec_url}: {exc}")
            return []
        if spec_courses and hasattr(self.db, "save_specialization_cache"):
            self.db.save_specialization_cache(
                spec_url,
                [
                    {
                        "title": c.title,
                        "url": c.url,
                        "specialization_title": str(getattr(c, "specialization_title", "") or ""),
                    }
                    for c in spec_courses
                ],
            )
        return spec_courses

    def _sync_offline_library_roots(self) -> None:
        if self._download_videos and hasattr(self.db, "sync_library_roots_to_registry"):
            try:
                synced = self.db.sync_library_roots_to_registry(
                    [self.library_root, *self.extra_library_roots],
                    stop_event=self._stop_event,
                )
                if synced > 0:
                    self._emit(
                        f"Synced {synced} existing video(s) from connected drives into permanent offline registry."
                    )
            except Exception:
                pass

    def _handle_existing_or_offline_video(
        self,
        page: Page,
        course: DiscoveredCourse,
        mod_name: str,
        course_folder: str,
        mod_id: int,
        mod_folder: str,
        lesson: DiscoveredLesson,
    ) -> bool:
        existing = self._find_existing_lesson(mod_id, lesson)
        if existing is not None:
            if not Path(existing["video_path"]).is_file():
                relocated = self._find_existing_disk_video(course_folder, mod_folder, lesson)
                if relocated is not None:
                    try:
                        relocated_probe = self._probe_video(relocated, full_decode=True)
                    except Exception:
                        relocated_probe = None
                    if relocated_probe is not None and relocated_probe.is_valid:
                        self.db.update_lesson_video_path(existing["id"], str(relocated))
                        self.db.update_lesson_media(
                            lesson_id=existing["id"],
                            resolution=relocated_probe.resolution,
                            width=relocated_probe.width,
                            height=relocated_probe.height,
                            duration_seconds=relocated_probe.duration_seconds,
                            file_size_bytes=relocated.stat().st_size,
                            file_hash=self._compute_sha256(relocated),
                            status=relocated_probe.status,
                        )
                        self._verified_this_run.add((mod_id, lesson.url))
                        self._emit(f"Relinked existing video: {lesson.title} -> {relocated}")
            if self._auto_complete_videos:
                self._ensure_video_completed_in_run(page, course, mod_name, lesson)
            else:
                self._emit(f"Already downloaded, skipping: {lesson.title}")
            return True
        if self._adopt_existing_library_video(course_folder, mod_folder, mod_id, lesson):
            if self._auto_complete_videos:
                self._ensure_video_completed_in_run(page, course, mod_name, lesson)
            return True
        if hasattr(self.db, "is_video_in_offline_registry"):
            reg_hit = self.db.is_video_in_offline_registry(course.title, lesson.title)
            if reg_hit is not None:
                self._emit(
                    f"Already downloaded earlier (offline registry: {reg_hit['source_path']}), "
                    f"skipping re-download: {lesson.title}"
                )
                if self._auto_complete_videos:
                    self._ensure_video_completed_in_run(page, course, mod_name, lesson)
                return True
        return False

    def _enqueue_sibling_specialization_courses(
        self,
        page: Page,
        parent_specs: list[str],
        inspected_specs: set[str],
        queued_slugs: set[str],
        course_queue: list[DiscoveredCourse],
        insert_at: int | None = None,
    ) -> None:
        if not parent_specs or not self._auto_enroll or self._stop_event.is_set():
            return
        next_idx = len(course_queue) if insert_at is None else max(0, min(insert_at, len(course_queue)))
        for spec_url in parent_specs:
            norm_spec = spec_url.lower()
            if norm_spec in inspected_specs:
                continue
            inspected_specs.add(norm_spec)
            for spec_course in self._collect_cached_or_live_spec_courses(page, spec_url):
                sib_slug = (_extract_course_slug(spec_course.url) or spec_course.url).lower()
                if (
                    getattr(spec_course, "is_completed", False)
                    or sib_slug in self._resumed_completed_course_keys
                    or (
                        hasattr(self, "_is_course_completed_cached_for_mode")
                        and self._is_course_completed_cached_for_mode(sib_slug)
                    )
                ):
                    continue
                if sib_slug not in queued_slugs:
                    queued_slugs.add(sib_slug)
                    course_queue.insert(next_idx, spec_course)
                    next_idx += 1
                    self._emit(
                        f"Queued sibling specialization course next (finish specialization first): "
                        f"{spec_course.title}"
                    )
                else:
                    # If this sibling is already queued later, pull it forward so the whole
                    # specialization completes consecutively before moving to another course.
                    for existing_idx in range(next_idx, len(course_queue)):
                        existing_slug = (
                            _extract_course_slug(course_queue[existing_idx].url)
                            or course_queue[existing_idx].url
                        ).lower()
                        if existing_slug == sib_slug:
                            moved = course_queue.pop(existing_idx)
                            course_queue.insert(next_idx, moved)
                            next_idx += 1
                            self._emit(
                                f"Prioritized sibling specialization course next: {moved.title}"
                            )
                            break

    def _ensure_course_and_module_rows(
        self, course: DiscoveredCourse, modules: list[DiscoveredModule]
    ) -> tuple[str, dict[str, tuple[int, str]]]:
        spec_title = str(getattr(course, "specialization_title", "") or "").strip()
        course_name_key = course.title.strip()
        base_course_folder = sanitize_filename(course_name_key)
        if not self._download_videos:
            course_folder = (
                str(Path(sanitize_filename(spec_title)) / base_course_folder)
                if spec_title
                else base_course_folder
            )
            return course_folder, {
                mod.name.strip(): (0, sanitize_filename(mod.name.strip()))
                for mod in modules
            }

        existing_courses = {c["name"].strip(): c for c in self.db.list_courses()}
        if course_name_key in existing_courses:
            course_id = existing_courses[course_name_key]["id"]
            base_course_folder = existing_courses[course_name_key]["folder_name"]
        else:
            course_id = self.db.add_course(course_name_key)
        course_folder = (
            str(Path(sanitize_filename(spec_title)) / base_course_folder)
            if spec_title
            else base_course_folder
        )
        existing_mods = {m["name"].strip(): m for m in self.db.list_modules(course_id)}
        mod_map: dict[str, tuple[int, str]] = {}
        for mod in modules:
            mod_name_key = mod.name.strip()
            if mod_name_key in existing_mods:
                mod_id = existing_mods[mod_name_key]["id"]
                mod_folder = existing_mods[mod_name_key]["folder_name"]
            else:
                mod_id = self.db.add_module(course_id, mod_name_key)
                mod_folder = sanitize_filename(mod_name_key)
                existing_mods[mod_name_key] = {"id": mod_id, "folder_name": mod_folder}
            mod_map[mod_name_key] = (mod_id, mod_folder)
        return course_folder, mod_map

    def cleanup_stale_staging(
        self,
        max_age_hours: float = 24.0,
        active_paths: set[Path] | None = None,
    ) -> int:
        """Remove orphaned files from staging_dir older than max_age_hours."""
        if not self.staging_dir.is_dir():
            return 0
        cutoff = time.time() - max(0.0, max_age_hours) * 3600.0
        protected: set[Path] = set()
        for p in active_paths or ():
            try:
                protected.add(p.resolve())
            except OSError:
                protected.add(p)
        removed = 0
        try:
            entries = list(self.staging_dir.iterdir())
        except OSError:
            return 0
        for entry in entries:
            if not entry.is_file():
                continue
            try:
                if entry.resolve() in protected:
                    continue
                if entry.stat().st_mtime > cutoff:
                    continue
                entry.unlink(missing_ok=True)
                removed += 1
            except OSError:
                continue
        if removed:
            self._emit(f"Cleaned up {removed} stale file(s) from staging directory.")
        return removed
