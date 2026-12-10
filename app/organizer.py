"""Video, subtitle, and transcript organizer for Universal Coursera Study Manager V2."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from app.database import Database, sanitize_filename
from app.ffprobe_checker import VideoProbeResult, probe_video, verify_txt, verify_vtt
from app.security import safe_resolve_under

SUPPORTED_VIDEO_EXT = ".mp4"
SUPPORTED_SUBTITLE_EXT = ".vtt"
SUPPORTED_TRANSCRIPT_EXT = ".txt"
MIN_FREE_BYTES = 500 * 1024 * 1024  # 500 MB warning threshold
_IMPORT_LOCK = threading.RLock()
_STAGING_HASH_SUFFIX_RE = re.compile(r"_[0-9a-f]{12}$", re.IGNORECASE)


@dataclass
class ImportSummary:
    """Summary of an import operation."""

    imported_count: int = 0
    upgraded_count: int = 0
    duplicate_count: int = 0
    corrupted_count: int = 0
    skipped_count: int = 0


def compute_sha256(file_path: Path, chunk_size: int = 1024 * 1024) -> str:
    """Compute SHA-256 hash of a file without loading it into RAM."""
    hasher = hashlib.sha256()
    with file_path.open("rb") as f:
        while chunk := f.read(chunk_size):
            hasher.update(chunk)
    return hasher.hexdigest()


def _normalize_stem(path: Path) -> str:
    """Normalize file stem, stripping common language suffixes like .en or .en-US."""
    stem = path.stem
    for suffix in (".en-US", ".en-GB", ".en", ".eng"):
        if stem.lower().endswith(suffix.lower()):
            return stem[: -len(suffix)]
    return stem


def _copy_companions(
    source_video: Path,
    destination_video: Path,
    subtitles: dict[str, Path],
    transcripts: dict[str, Path],
    move_files: bool = False,
) -> tuple[Path | None, Path | None]:
    """Copy or move verified sidecars whose normalized filename matches the video."""
    stem_key = _normalize_stem(source_video).lower()
    copied: list[Path | None] = []
    for extension, companions in ((".vtt", subtitles), (".txt", transcripts)):
        source = companions.get(stem_key)
        if source is None:
            copied.append(None)
            continue
        destination = destination_video.with_suffix(extension)
        if move_files:
            shutil.move(str(source), str(destination))
        else:
            shutil.copy2(source, destination)
        copied.append(destination)
    return copied[0], copied[1]


def cleanup_stale_staging(
    staging_dir: Path,
    max_age_hours: float = 24.0,
    exclude_paths: set[Path] | None = None,
) -> int:
    """Remove orphaned files in staging_dir (and _corrupted/) older than max_age_hours."""
    if not staging_dir.exists() or not staging_dir.is_dir():
        return 0
    cutoff = time.time() - max(0.0, float(max_age_hours)) * 3600.0
    excluded: set[Path] = set()
    for p in exclude_paths or ():
        try:
            excluded.add(Path(p).resolve())
        except OSError:
            pass

    removed = 0
    scan_dirs = [staging_dir]
    corrupted_dir = staging_dir / "_corrupted"
    if corrupted_dir.is_dir():
        scan_dirs.append(corrupted_dir)

    for folder in scan_dirs:
        try:
            entries = list(folder.iterdir())
        except OSError:
            continue
        for entry in entries:
            if not entry.is_file():
                continue
            try:
                resolved = entry.resolve()
                if resolved in excluded:
                    continue
                if entry.stat().st_mtime < cutoff:
                    entry.unlink(missing_ok=True)
                    removed += 1
            except OSError:
                continue
    return removed


def import_files_to_module(
    db: Database,
    library_root: Path,
    course_folder: str,
    module_id: int,
    module_folder: str,
    file_paths: list[Path],
    progress_cb: Callable[[str], None] | None = None,
    duplicate_handling: str = "skip",
    video_probes: dict[str, VideoProbeResult] | None = None,
    move_files: bool = False,
    course_name: str | None = None,
) -> ImportSummary:
    """
    Import officially downloaded MP4, VTT, and TXT files into Course > Module folder.
    Skips unrelated files, detects duplicates and corrupted videos, numbers sequentially.
    """
    with _IMPORT_LOCK:
        return _import_files_to_module_locked(
            db=db,
            library_root=library_root,
            course_folder=course_folder,
            module_id=module_id,
            module_folder=module_folder,
            file_paths=file_paths,
            progress_cb=progress_cb,
            duplicate_handling=duplicate_handling,
            video_probes=video_probes,
            move_files=move_files,
            course_name=course_name,
        )


def _import_files_to_module_locked(
    db: Database,
    library_root: Path,
    course_folder: str,
    module_id: int,
    module_folder: str,
    file_paths: list[Path],
    progress_cb: Callable[[str], None] | None = None,
    duplicate_handling: str = "skip",
    video_probes: dict[str, VideoProbeResult] | None = None,
    move_files: bool = False,
    course_name: str | None = None,
) -> ImportSummary:
    summary = ImportSummary()
    effective_course_name = course_name or Path(course_folder).name
    dest_dir = safe_resolve_under(library_root, course_folder, module_folder)
    dest_dir.mkdir(parents=True, exist_ok=True)

    try:
        free_bytes = shutil.disk_usage(dest_dir).free
        if free_bytes < MIN_FREE_BYTES:
            db.log_activity(
                "WARNING",
                f"Low disk space on {dest_dir.drive or dest_dir}: {free_bytes // (1024 * 1024)} MB free.",
            )
    except OSError:
        pass

    videos: list[Path] = []
    subtitles: dict[str, Path] = {}
    transcripts: dict[str, Path] = {}

    for p in sorted(file_paths, key=lambda x: x.name.lower()):
        if not p.is_file():
            continue
        ext = p.suffix.lower()
        if ext == SUPPORTED_VIDEO_EXT:
            videos.append(p)
        elif ext == SUPPORTED_SUBTITLE_EXT:
            if verify_vtt(p):
                subtitles[_normalize_stem(p).lower()] = p
            else:
                summary.skipped_count += 1
                db.log_activity("SKIP", f"Skipped invalid subtitle file: {p.name}")
        elif ext == SUPPORTED_TRANSCRIPT_EXT:
            if verify_txt(p):
                transcripts[_normalize_stem(p).lower()] = p
            else:
                summary.skipped_count += 1
                db.log_activity("SKIP", f"Skipped invalid transcript file: {p.name}")
        else:
            summary.skipped_count += 1
            db.log_activity("SKIP", f"Skipped non-video/unrelated file: {p.name}")

    for video_path in videos:
        raw_stem = video_path.stem.strip()
        title = _STAGING_HASH_SUFFIX_RE.sub("", raw_stem).strip() or raw_stem
        safe_title = sanitize_filename(title)
        try:
            file_size = video_path.stat().st_size
            file_hash = compute_sha256(video_path)
        except OSError as exc:
            summary.skipped_count += 1
            db.log_activity("WARNING", f"Skipped inaccessible video {video_path.name}: {exc}")
            continue

        existing_title = db.find_by_title_in_module(module_id, title)
        if existing_title is None and raw_stem != title:
            existing_title = db.find_by_title_in_module(module_id, raw_stem)
        probe = (video_probes or {}).get(str(video_path.resolve())) or probe_video(
            video_path, full_decode=True
        )
        status = probe.status
        if not probe.is_valid:
            summary.corrupted_count += 1
            if move_files:
                if video_path.parent.name == "_corrupted":
                    video_path.unlink(missing_ok=True)
                else:
                    corrupted_dir = video_path.parent / "_corrupted"
                    try:
                        corrupted_dir.mkdir(parents=True, exist_ok=True)
                        quarantine_dest = corrupted_dir / video_path.name
                        if quarantine_dest.exists():
                            quarantine_dest = corrupted_dir / f"{video_path.stem}_{int(time.time())}{video_path.suffix}"
                        shutil.move(str(video_path), str(quarantine_dest))
                    except OSError:
                        video_path.unlink(missing_ok=True)
                msg = f"Quarantined corrupted staged video: {video_path.name} ({probe.error or probe.status})"
                db.log_activity("WARNING", msg)
                if progress_cb:
                    progress_cb(msg)
                continue

        if (
            duplicate_handling == "repair_invalid"
            and existing_title is not None
            and probe.is_valid
        ):
            existing_video = Path(existing_title["video_path"])
            existing_probe = probe_video(existing_video, full_decode=True)
            if not existing_probe.is_valid:
                existing_video.parent.mkdir(parents=True, exist_ok=True)
                if move_files:
                    shutil.move(str(video_path), str(existing_video))
                else:
                    shutil.copy2(video_path, existing_video)
                subtitle, transcript = _copy_companions(
                    video_path, existing_video, subtitles, transcripts, move_files=move_files
                )
                db.update_lesson_media(
                    lesson_id=existing_title["id"],
                    resolution=probe.resolution,
                    width=probe.width,
                    height=probe.height,
                    duration_seconds=probe.duration_seconds,
                    file_size_bytes=file_size,
                    file_hash=file_hash,
                    status=status,
                    subtitle_path=str(subtitle) if subtitle else None,
                    transcript_path=str(transcript) if transcript else None,
                )
                if hasattr(db, "record_offline_video"):
                    db.record_offline_video(
                        effective_course_name, title, str(existing_video), file_size
                    )
                summary.upgraded_count += 1
                msg = f"Repaired '{title}' with a verified video ({probe.resolution})"
                db.log_activity("IMPORT", msg)
                if progress_cb:
                    progress_cb(msg)
                continue

        existing_hash = (
            db.find_by_hash_in_module(module_id, file_hash)
            if hasattr(db, "find_by_hash_in_module")
            else db.find_by_hash(file_hash)
        )
        if existing_hash is not None and not (
            duplicate_handling == "repair_invalid" and existing_title is None
        ):
            if existing_title is not None:
                existing_video = Path(existing_title["video_path"])
                subtitle, transcript = _copy_companions(
                    video_path, existing_video, subtitles, transcripts, move_files=move_files
                )
                if subtitle or transcript:
                    db.update_lesson_media(
                        lesson_id=existing_title["id"],
                        resolution=existing_title["resolution"],
                        width=int(existing_title.get("width") or 0),
                        height=int(existing_title.get("height") or 0),
                        duration_seconds=float(existing_title.get("duration_seconds") or 0),
                        file_size_bytes=int(existing_title.get("file_size_bytes") or file_size),
                        file_hash=existing_title["file_hash"],
                        status=existing_title["status"],
                        subtitle_path=str(subtitle) if subtitle else None,
                        transcript_path=str(transcript) if transcript else None,
                    )
            if move_files and video_path.exists():
                existing_hash_path = Path(str(existing_hash.get("video_path") or ""))
                if not existing_hash_path.exists() or video_path.resolve() != existing_hash_path.resolve():
                    video_path.unlink(missing_ok=True)
            summary.duplicate_count += 1
            msg = f"Duplicate skipped: {video_path.name} (matches '{existing_hash['title']}')"
            db.log_activity("DUPLICATE", msg)
            if progress_cb:
                progress_cb(msg)
            continue

        # Check if same lesson title already exists in this module
        if existing_title is not None:
            if (
                duplicate_handling == "keep_highest_quality"
                and probe.is_valid
                and probe.height > int(existing_title.get("height") or 0)
            ):
                dest_video = Path(existing_title["video_path"])
                dest_video.parent.mkdir(parents=True, exist_ok=True)
                if move_files:
                    shutil.move(str(video_path), str(dest_video))
                else:
                    shutil.copy2(video_path, dest_video)
                subtitle, transcript = _copy_companions(
                    video_path, dest_video, subtitles, transcripts, move_files=move_files
                )
                db.update_lesson_media(
                    lesson_id=existing_title["id"],
                    resolution=probe.resolution,
                    width=probe.width,
                    height=probe.height,
                    duration_seconds=probe.duration_seconds,
                    file_size_bytes=file_size,
                    file_hash=file_hash,
                    status=status,
                    subtitle_path=str(subtitle) if subtitle else None,
                    transcript_path=str(transcript) if transcript else None,
                )
                if hasattr(db, "record_offline_video"):
                    db.record_offline_video(
                        effective_course_name, title, str(dest_video), file_size
                    )
                summary.upgraded_count += 1
                msg = f"Upgraded '{title}' to {probe.resolution}"
                db.log_activity("IMPORT", msg)
                if progress_cb:
                    progress_cb(msg)
                continue
            else:
                if move_files and video_path.exists():
                    existing_title_path = Path(str(existing_title.get("video_path") or ""))
                    if not existing_title_path.exists() or video_path.resolve() != existing_title_path.resolve():
                        video_path.unlink(missing_ok=True)
                summary.duplicate_count += 1
                msg = f"Duplicate title skipped: {video_path.name}"
                db.log_activity("DUPLICATE", msg)
                if progress_cb:
                    progress_cb(msg)
                continue

        lesson_num = db.get_next_lesson_number(module_id)
        while (dest_dir / f"{lesson_num:02d} - {safe_title}{SUPPORTED_VIDEO_EXT}").exists():
            lesson_num += 1
        prefix = f"{lesson_num:02d} - {safe_title}"

        dest_video = dest_dir / f"{prefix}{SUPPORTED_VIDEO_EXT}"
        stem_key = _normalize_stem(video_path).lower()
        orig_sub = subtitles.get(stem_key)
        orig_txt = transcripts.get(stem_key)
        if move_files:
            shutil.move(str(video_path), str(dest_video))
        else:
            shutil.copy2(video_path, dest_video)
        dest_sub, dest_txt = _copy_companions(
            video_path, dest_video, subtitles, transcripts, move_files=move_files
        )

        try:
            db.add_lesson(
                module_id=module_id,
                lesson_number=lesson_num,
                title=title,
                video_path=str(dest_video),
                subtitle_path=str(dest_sub) if dest_sub else None,
                transcript_path=str(dest_txt) if dest_txt else None,
                resolution=probe.resolution,
                file_size_bytes=file_size,
                file_hash=file_hash,
                status=status,
                width=probe.width,
                height=probe.height,
                duration_seconds=probe.duration_seconds,
            )
        except Exception:
            if move_files:
                if dest_video.exists() and not video_path.exists():
                    try:
                        shutil.move(str(dest_video), str(video_path))
                    except OSError:
                        pass
                if dest_sub is not None and orig_sub is not None and dest_sub.exists() and not orig_sub.exists():
                    try:
                        shutil.move(str(dest_sub), str(orig_sub))
                    except OSError:
                        pass
                if dest_txt is not None and orig_txt is not None and dest_txt.exists() and not orig_txt.exists():
                    try:
                        shutil.move(str(dest_txt), str(orig_txt))
                    except OSError:
                        pass
            else:
                dest_video.unlink(missing_ok=True)
                if dest_sub is not None:
                    dest_sub.unlink(missing_ok=True)
                if dest_txt is not None:
                    dest_txt.unlink(missing_ok=True)
            raise

        if probe.is_valid and hasattr(db, "record_offline_video"):
            db.record_offline_video(
                effective_course_name, title, str(dest_video), file_size
            )

        summary.imported_count += 1
        msg = f"Imported {prefix}.mp4 [{probe.resolution}] ({status})"
        db.log_activity("IMPORT" if probe.is_valid else "WARNING", msg)
        if progress_cb:
            progress_cb(msg)

    # Write local offline metadata indexes (course_info.json & lesson_info.json)
    try:
        course_dir = safe_resolve_under(library_root, course_folder)
        course_info_path = course_dir / "course_info.json"
        course_info_path.write_text(
            json.dumps({"course_folder": course_folder}, indent=2), encoding="utf-8"
        )
        lessons_meta = db.list_lessons(module_id)
        (dest_dir / "lesson_info.json").write_text(
            json.dumps(lessons_meta, indent=2), encoding="utf-8"
        )
    except OSError:
        pass

    return summary
