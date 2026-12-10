"""SQLite database layer for Universal Coursera Study Manager V2."""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import time
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from app.security import redact_sensitive


def sanitize_filename(name: str) -> str:
    """Sanitize a string for safe Windows folder and file names."""
    cleaned = re.sub(r'[<>:"/\\|?*]', "_", name).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned.rstrip(". ") or "Untitled"


def normalize_registry_key(text: str) -> str:
    """Normalize a course or video title for drive-independent offline registry matching."""
    cleaned = str(text or "").strip()
    cleaned = re.sub(r"^\d{1,3}\s*[-._]\s*", "", cleaned)
    cleaned = re.sub(r"_[0-9a-f]{12}$", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"[^a-z0-9]+", " ", cleaned.lower()).strip()
    return cleaned


class Database:
    """Manages local SQLite storage with safe migrations and thread locking for V2."""

    def __init__(self, db_path: Path | str = "coursera_manager.db") -> None:
        self.db_path = Path(db_path)
        self._lock = threading.RLock()
        self._closed = False
        self._log_write_count = 0
        self._log_handler: RotatingFileHandler | None = None
        self.conn = sqlite3.connect(self.db_path, timeout=30.0, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self._lock:
            self.conn.execute("PRAGMA foreign_keys = ON;")
            self.conn.execute("PRAGMA journal_mode = WAL;")
        self._init_schema()
        self._run_migrations()
        self.prune_old_logs(keep=10000)

    def __enter__(self) -> Database:
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    def _init_schema(self) -> None:
        with self._lock:
            with self.conn:
                self.conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS courses (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        name TEXT NOT NULL UNIQUE,
                        folder_name TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS modules (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        course_id INTEGER NOT NULL,
                        name TEXT NOT NULL,
                        folder_name TEXT NOT NULL,
                        sort_order INTEGER NOT NULL DEFAULT 1,
                        created_at TEXT NOT NULL,
                        UNIQUE(course_id, name),
                        FOREIGN KEY(course_id) REFERENCES courses(id) ON DELETE CASCADE
                    );

                    CREATE TABLE IF NOT EXISTS lessons (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        module_id INTEGER NOT NULL,
                        lesson_number INTEGER NOT NULL,
                        title TEXT NOT NULL,
                        video_path TEXT NOT NULL,
                        subtitle_path TEXT,
                        transcript_path TEXT,
                        resolution TEXT NOT NULL,
                        width INTEGER NOT NULL DEFAULT 0,
                        height INTEGER NOT NULL DEFAULT 0,
                        duration_seconds REAL NOT NULL DEFAULT 0.0,
                        file_size_bytes INTEGER NOT NULL DEFAULT 0,
                        file_hash TEXT NOT NULL,
                        status TEXT NOT NULL DEFAULT 'OK',
                        imported_at TEXT NOT NULL,
                        FOREIGN KEY(module_id) REFERENCES modules(id) ON DELETE CASCADE
                    );

                    CREATE TABLE IF NOT EXISTS activity_logs (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        timestamp TEXT NOT NULL,
                        level TEXT NOT NULL,
                        message TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS settings (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS download_queue (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        course_id INTEGER,
                        module_id INTEGER,
                        title TEXT NOT NULL,
                        url TEXT NOT NULL,
                        dest_path TEXT NOT NULL,
                        status TEXT NOT NULL DEFAULT 'queued',
                        progress_bytes INTEGER NOT NULL DEFAULT 0,
                        total_bytes INTEGER NOT NULL DEFAULT 0,
                        error_message TEXT,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS external_video_registry (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        course_norm TEXT NOT NULL,
                        title_norm TEXT NOT NULL,
                        source_path TEXT NOT NULL,
                        file_size_bytes INTEGER NOT NULL DEFAULT 0,
                        last_seen_at TEXT NOT NULL,
                        UNIQUE(course_norm, title_norm)
                    );

                    CREATE INDEX IF NOT EXISTS idx_lessons_hash ON lessons(file_hash);
                    CREATE INDEX IF NOT EXISTS idx_lessons_module ON lessons(module_id);
                    CREATE INDEX IF NOT EXISTS idx_dl_status ON download_queue(status);
                    CREATE INDEX IF NOT EXISTS idx_ext_reg_lookup ON external_video_registry(course_norm, title_norm);
                    """
                )

    def _run_migrations(self) -> None:
        """Safely migrate V1 databases without destroying existing records."""
        with self._lock:
            existing_cols = {
                row["name"]
                for row in self.conn.execute("PRAGMA table_info(lessons)").fetchall()
            }
            with self.conn:
                if "width" not in existing_cols:
                    self.conn.execute("ALTER TABLE lessons ADD COLUMN width INTEGER NOT NULL DEFAULT 0")
                if "height" not in existing_cols:
                    self.conn.execute("ALTER TABLE lessons ADD COLUMN height INTEGER NOT NULL DEFAULT 0")
                if "duration_seconds" not in existing_cols:
                    self.conn.execute(
                        "ALTER TABLE lessons ADD COLUMN duration_seconds REAL NOT NULL DEFAULT 0.0"
                    )
                if "video_codec" not in existing_cols:
                    self.conn.execute("ALTER TABLE lessons ADD COLUMN video_codec TEXT NOT NULL DEFAULT ''")
                if "audio_codec" not in existing_cols:
                    self.conn.execute("ALTER TABLE lessons ADD COLUMN audio_codec TEXT NOT NULL DEFAULT ''")
                if "has_audio" not in existing_cols:
                    self.conn.execute("ALTER TABLE lessons ADD COLUMN has_audio INTEGER NOT NULL DEFAULT 0")
                if "decode_ok" not in existing_cols:
                    self.conn.execute("ALTER TABLE lessons ADD COLUMN decode_ok INTEGER NOT NULL DEFAULT 0")

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if self._log_handler is not None:
                try:
                    self._log_handler.close()
                except Exception:
                    pass
                self._log_handler = None
            self.conn.close()

    # --- Settings ---
    def get_setting(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self.conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._lock:
            if self._closed:
                return
            with self.conn:
                self.conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, str(value)),
                )

    # --- Courses ---
    def add_course(self, name: str) -> int:
        name = name.strip()
        if not name:
            raise ValueError("Course name cannot be empty.")
        folder_name = sanitize_filename(name)
        now = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            if self._closed:
                raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
            with self.conn:
                cur = self.conn.execute(
                    "INSERT INTO courses (name, folder_name, created_at) VALUES (?, ?, ?)",
                    (name, folder_name, now),
                )
                return int(cur.lastrowid)

    def list_courses(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT id, name, folder_name, created_at FROM courses ORDER BY name COLLATE NOCASE"
            ).fetchall()
            return [dict(r) for r in rows]

    def update_course(self, course_id: int, new_name: str) -> None:
        new_name = new_name.strip()
        if not new_name:
            raise ValueError("Course name cannot be empty.")
        folder_name = sanitize_filename(new_name)
        with self._lock:
            if self._closed:
                return
            with self.conn:
                self.conn.execute(
                    "UPDATE courses SET name = ?, folder_name = ? WHERE id = ?",
                    (new_name, folder_name, course_id),
                )

    def delete_course(self, course_id: int) -> None:
        with self._lock:
            if self._closed:
                return
            with self.conn:
                self.conn.execute("DELETE FROM courses WHERE id = ?", (course_id,))

    # --- Modules ---
    def add_module(self, course_id: int, name: str) -> int:
        name = name.strip()
        if not name:
            raise ValueError("Module name cannot be empty.")
        folder_name = sanitize_filename(name)
        now = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            if self._closed:
                raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
            row = self.conn.execute(
                "SELECT COALESCE(MAX(sort_order), 0) + 1 AS next_order FROM modules WHERE course_id = ?",
                (course_id,),
            ).fetchone()
            next_order = int(row["next_order"])
            with self.conn:
                cur = self.conn.execute(
                    "INSERT INTO modules (course_id, name, folder_name, sort_order, created_at) VALUES (?, ?, ?, ?, ?)",
                    (course_id, name, folder_name, next_order, now),
                )
                return int(cur.lastrowid)

    def list_modules(self, course_id: int) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT id, course_id, name, folder_name, sort_order, created_at "
                "FROM modules WHERE course_id = ? ORDER BY sort_order, id",
                (course_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def update_module(self, module_id: int, new_name: str) -> None:
        new_name = new_name.strip()
        if not new_name:
            raise ValueError("Module name cannot be empty.")
        folder_name = sanitize_filename(new_name)
        with self._lock:
            if self._closed:
                return
            with self.conn:
                self.conn.execute(
                    "UPDATE modules SET name = ?, folder_name = ? WHERE id = ?",
                    (new_name, folder_name, module_id),
                )

    def delete_module(self, module_id: int) -> None:
        with self._lock:
            if self._closed:
                return
            with self.conn:
                self.conn.execute("DELETE FROM modules WHERE id = ?", (module_id,))

    # --- Lessons ---
    def get_next_lesson_number(self, module_id: int) -> int:
        with self._lock:
            row = self.conn.execute(
                "SELECT COALESCE(MAX(lesson_number), 0) + 1 AS next_num FROM lessons WHERE module_id = ?",
                (module_id,),
            ).fetchone()
            return int(row["next_num"])

    def find_by_hash(self, file_hash: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM lessons WHERE file_hash = ? LIMIT 1",
                (file_hash,),
            ).fetchone()
            return dict(row) if row else None

    def find_by_hash_in_module(self, module_id: int, file_hash: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM lessons WHERE module_id = ? AND file_hash = ? LIMIT 1",
                (module_id, file_hash),
            ).fetchone()
            return dict(row) if row else None

    def find_by_title_in_module(self, module_id: int, title: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM lessons WHERE module_id = ? AND lower(title) = lower(?) LIMIT 1",
                (module_id, title.strip()),
            ).fetchone()
            return dict(row) if row else None

    def add_lesson(
        self,
        module_id: int,
        lesson_number: int,
        title: str,
        video_path: str,
        subtitle_path: str | None,
        transcript_path: str | None,
        resolution: str,
        file_size_bytes: int,
        file_hash: str,
        status: str = "OK",
        width: int = 0,
        height: int = 0,
        duration_seconds: float = 0.0,
    ) -> int:
        now = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            if self._closed:
                raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
            with self.conn:
                cur = self.conn.execute(
                    """
                    INSERT INTO lessons (
                        module_id, lesson_number, title, video_path, subtitle_path,
                        transcript_path, resolution, width, height, duration_seconds,
                        file_size_bytes, file_hash, status, imported_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        module_id,
                        lesson_number,
                        title,
                        video_path,
                        subtitle_path,
                        transcript_path,
                        resolution,
                        width,
                        height,
                        duration_seconds,
                        file_size_bytes,
                        file_hash,
                        status,
                        now,
                    ),
                )
                return int(cur.lastrowid)

    def update_lesson_media(
        self,
        lesson_id: int,
        resolution: str,
        width: int,
        height: int,
        duration_seconds: float,
        file_size_bytes: int,
        file_hash: str,
        status: str,
        subtitle_path: str | None = None,
        transcript_path: str | None = None,
    ) -> None:
        with self._lock:
            if self._closed:
                return
            with self.conn:
                self.conn.execute(
                    """
                    UPDATE lessons
                    SET resolution = ?, width = ?, height = ?, duration_seconds = ?,
                        file_size_bytes = ?, file_hash = ?, status = ?,
                        subtitle_path = COALESCE(?, subtitle_path),
                        transcript_path = COALESCE(?, transcript_path)
                    WHERE id = ?
                    """,
                    (
                        resolution,
                        width,
                        height,
                        duration_seconds,
                        file_size_bytes,
                        file_hash,
                        status,
                        subtitle_path,
                        transcript_path,
                        lesson_id,
                    ),
                )

    def update_lesson_verification(
        self,
        lesson_id: int,
        status: str,
        resolution: str,
        video_codec: str,
        audio_codec: str,
        has_audio: bool,
        decode_ok: bool,
    ) -> None:
        with self._lock:
            if self._closed:
                return
            with self.conn:
                self.conn.execute(
                    """
                    UPDATE lessons
                    SET status = ?, resolution = ?, video_codec = ?, audio_codec = ?,
                        has_audio = ?, decode_ok = ?
                    WHERE id = ?
                    """,
                    (
                        status,
                        resolution,
                        video_codec,
                        audio_codec,
                        int(has_audio),
                        int(decode_ok),
                        lesson_id,
                    ),
                )

    def update_lesson_video_path(self, lesson_id: int, video_path: str) -> None:
        with self._lock:
            if self._closed:
                return
            with self.conn:
                self.conn.execute(
                    "UPDATE lessons SET video_path = ? WHERE id = ?",
                    (video_path, lesson_id),
                )

    def list_lessons(self, module_id: int) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM lessons WHERE module_id = ? ORDER BY lesson_number, id",
                (module_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def list_all_lessons(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM lessons ORDER BY id DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    def search_lessons(self, query: str) -> list[dict[str, Any]]:
        """Search local lessons by title or transcript content (100% offline)."""
        q = query.strip().lower()
        if not q:
            return []
        with self._lock:
            rows = self.conn.execute(
                """
                SELECT l.*, m.name AS module_name, c.name AS course_name
                FROM lessons l
                JOIN modules m ON l.module_id = m.id
                JOIN courses c ON m.course_id = c.id
                ORDER BY c.name, m.sort_order, l.lesson_number
                """
            ).fetchall()
        matches: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            if q in item["title"].lower() or q in item["course_name"].lower() or q in item["module_name"].lower():
                matches.append(item)
                continue
            txt_path = item.get("transcript_path")
            if txt_path and Path(txt_path).exists():
                try:
                    if q in Path(txt_path).read_text(encoding="utf-8", errors="ignore").lower():
                        matches.append(item)
                except OSError:
                    pass
        return matches

    def get_library_stats(self) -> dict[str, Any]:
        with self._lock:
            row = self.conn.execute(
                """
                SELECT
                    (SELECT COUNT(*) FROM courses) AS total_courses,
                    (SELECT COUNT(*) FROM modules) AS total_modules,
                    COUNT(*) AS total_videos,
                    COALESCE(SUM(CASE WHEN status IN ('OK', 'Verified') THEN 1 ELSE 0 END), 0) AS completed_lessons,
                    COALESCE(SUM(CASE WHEN subtitle_path IS NULL OR transcript_path IS NULL THEN 1 ELSE 0 END), 0) AS missing_files,
                    COALESCE(SUM(file_size_bytes), 0) AS total_bytes,
                    COALESCE(SUM(CASE WHEN status NOT IN ('OK', 'Verified') THEN 1 ELSE 0 END), 0) AS issue_count
                FROM lessons
                """
            ).fetchone()
            return dict(row)

    # --- Download Queue ---
    def add_download_item(
        self, title: str, url: str, dest_path: str, course_id: int | None = None, module_id: int | None = None
    ) -> int:
        with self._lock:
            if self._closed:
                raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
            existing = self.conn.execute(
                "SELECT id FROM download_queue WHERE url = ? AND dest_path = ? AND status IN ('queued', 'downloading') LIMIT 1",
                (url, dest_path),
            ).fetchone()
            if existing:
                return int(existing["id"])

            now = datetime.now().isoformat(timespec="seconds")
            with self.conn:
                cur = self.conn.execute(
                    """
                    INSERT INTO download_queue (
                        course_id, module_id, title, url, dest_path, status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, 'queued', ?, ?)
                    """,
                    (course_id, module_id, title, url, dest_path, now, now),
                )
                return int(cur.lastrowid)

    def list_download_items(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM download_queue ORDER BY id DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    def update_download_item(
        self,
        item_id: int,
        status: str,
        progress_bytes: int | None = None,
        total_bytes: int | None = None,
        error_message: str | None = None,
    ) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            if self._closed:
                return
            with self.conn:
                self.conn.execute(
                    """
                    UPDATE download_queue
                    SET status = ?,
                        progress_bytes = COALESCE(?, progress_bytes),
                        total_bytes = COALESCE(?, total_bytes),
                        error_message = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (status, progress_bytes, total_bytes, error_message, now, item_id),
                )

    # --- Backup & Restore ---
    def backup_database(self, backup_path: Path | str) -> Path:
        target = Path(backup_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            dst = sqlite3.connect(target)
            try:
                self.conn.backup(dst)
            finally:
                dst.close()
        return target

    def restore_database(self, backup_path: Path | str) -> None:
        src_path = Path(backup_path)
        if not src_path.exists():
            raise FileNotFoundError(f"Backup file not found: {src_path}")
        with self._lock:
            if self._closed:
                raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
            src = sqlite3.connect(src_path)
            try:
                row = src.execute("PRAGMA integrity_check;").fetchone()
                status = str(row[0]).strip().lower() if row else "unknown"
                if status != "ok":
                    raise ValueError(f"Backup database failed integrity check: {status}")
                src.backup(self.conn)
                self._run_migrations()
            finally:
                src.close()

    # --- Activity Logs ---
    def log_activity(self, level: str, message: str) -> None:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        clean_msg = redact_sensitive(message)
        with self._lock:
            if self._closed:
                return
            with self.conn:
                self.conn.execute(
                    "INSERT INTO activity_logs (timestamp, level, message) VALUES (?, ?, ?)",
                    (now, level.upper(), clean_msg),
                )
            self._log_write_count += 1
            if self._log_write_count % 500 == 0:
                self.prune_old_logs(keep=10000)
            try:
                if self._log_handler is None:
                    log_dir = self.db_path.parent / "logs"
                    log_dir.mkdir(parents=True, exist_ok=True)
                    handler = RotatingFileHandler(
                        log_dir / "app.log",
                        maxBytes=1024 * 1024,
                        backupCount=3,
                        encoding="utf-8",
                    )
                    handler.setFormatter(
                        logging.Formatter("[%(asctime)s] [%(levelname)s] %(message)s")
                    )
                    self._log_handler = handler
                record = logging.LogRecord(
                    name="coursera_study_manager",
                    level=logging.INFO,
                    pathname=__file__,
                    lineno=0,
                    msg="[%s] %s",
                    args=(level.upper(), clean_msg),
                    exc_info=None,
                )
                self._log_handler.handle(record)
            except Exception:
                pass

    def list_logs(self, limit: int = 100, level: str | None = None) -> list[dict[str, Any]]:
        clean_level = str(level or "").strip().upper()
        with self._lock:
            if clean_level and clean_level != "ALL":
                rows = self.conn.execute(
                    "SELECT timestamp, level, message FROM activity_logs WHERE level = ? ORDER BY id DESC LIMIT ?",
                    (clean_level, limit),
                ).fetchall()
            else:
                rows = self.conn.execute(
                    "SELECT timestamp, level, message FROM activity_logs ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]

    def prune_old_logs(self, keep: int = 10000) -> int:
        """Delete oldest activity_logs rows beyond the newest `keep` entries."""
        keep_count = max(0, int(keep))
        with self._lock:
            if self._closed:
                return 0
            with self.conn:
                if keep_count == 0:
                    cur = self.conn.execute("DELETE FROM activity_logs")
                else:
                    cur = self.conn.execute(
                        """
                        DELETE FROM activity_logs
                        WHERE id <= (
                            SELECT id FROM activity_logs
                            ORDER BY id DESC
                            LIMIT 1 OFFSET ?
                        )
                        """,
                        (keep_count,),
                    )
                return int(cur.rowcount or 0)

    # --- Completed Course Cache ---
    def mark_course_completed_cache(
        self, course_slug: str, mode: str = "download+complete"
    ) -> None:
        slug = course_slug.strip().lower()
        if not slug:
            return
        prefix = (
            "completed_course_ac"
            if mode == "auto-complete-only"
            else "completed_course"
        )
        self.set_setting(
            f"{prefix}:{slug}",
            datetime.now().isoformat(timespec="seconds"),
        )

    def is_course_completed_cached(
        self, course_slug: str, mode: str | None = None
    ) -> bool:
        slug = course_slug.strip().lower()
        if not slug:
            return False
        if mode == "download+complete":
            return bool(self.get_setting(f"completed_course:{slug}", ""))
        return bool(
            self.get_setting(f"completed_course:{slug}", "")
            or self.get_setting(f"completed_course_ac:{slug}", "")
        )

    def clear_completed_course_cache(self) -> int:
        with self._lock:
            if self._closed:
                return 0
            with self.conn:
                cur = self.conn.execute("DELETE FROM settings WHERE key LIKE 'completed_course%'")
                cleared = int(cur.rowcount or 0)
                self.conn.execute("DELETE FROM settings WHERE key LIKE 'spec_cache:%'")
                return cleared

    def save_specialization_cache(
        self, spec_url: str, courses: list[dict[str, str]]
    ) -> None:
        key_suffix = spec_url.strip().lower()
        if not key_suffix:
            return
        self._set_json_setting(
            f"spec_cache:{key_suffix}",
            {"cached_at": time.time(), "courses": courses},
        )

    def load_specialization_cache(
        self, spec_url: str, max_age_seconds: int = 86400
    ) -> list[dict[str, str]] | None:
        key_suffix = spec_url.strip().lower()
        if not key_suffix:
            return None
        payload = self._get_json_setting(f"spec_cache:{key_suffix}", {})
        if not isinstance(payload, dict) or "courses" not in payload:
            return None
        cached_at = float(payload.get("cached_at") or 0.0)
        if max_age_seconds >= 0 and (time.time() - cached_at) > max_age_seconds:
            return None
        courses = payload.get("courses")
        if not isinstance(courses, list):
            return None
        return [dict(c) for c in courses if isinstance(c, dict)]

    # --- Runtime Agent State (JSON in settings) ---
    def _get_json_setting(self, key: str, default: Any) -> Any:
        raw = self.get_setting(key, "")
        if not raw:
            return default
        try:
            parsed = json.loads(raw)
        except Exception:
            return default
        return parsed if isinstance(parsed, type(default)) else default

    def _set_json_setting(self, key: str, payload: Any) -> None:
        self.set_setting(key, json.dumps(payload, ensure_ascii=False))

    def _delete_setting(self, key: str) -> None:
        with self._lock:
            if self._closed:
                return
            with self.conn:
                self.conn.execute("DELETE FROM settings WHERE key = ?", (key,))

    def save_pending_manual_items(self, items: list[dict[str, Any]]) -> None:
        self._set_json_setting("pending_manual_items", items)

    def load_pending_manual_items(self) -> list[dict[str, Any]]:
        data = self._get_json_setting("pending_manual_items", [])
        return [dict(item) for item in data if isinstance(item, dict)]

    def save_failed_items(self, items: list[dict[str, Any]]) -> None:
        self._set_json_setting("failed_completion_items", items)

    def load_failed_items(self) -> list[dict[str, Any]]:
        data = self._get_json_setting("failed_completion_items", [])
        return [dict(item) for item in data if isinstance(item, dict)]

    def clear_failed_items(self) -> None:
        self._delete_setting("failed_completion_items")

    def save_run_checkpoint(self, checkpoint: dict[str, Any]) -> None:
        self._set_json_setting("last_run_checkpoint", checkpoint)

    def load_run_checkpoint(self) -> dict[str, Any] | None:
        raw = self.get_setting("last_run_checkpoint", "")
        if not raw:
            return None
        try:
            parsed = json.loads(raw)
        except Exception:
            return None
        return dict(parsed) if isinstance(parsed, dict) else None

    def clear_run_checkpoint(self) -> None:
        self._delete_setting("last_run_checkpoint")

    # --- Diagnostics & Structured Run Telemetry ---
    def check_integrity(self) -> tuple[bool, str]:
        """Run SQLite PRAGMA integrity_check safely."""
        with self._lock:
            row = self.conn.execute("PRAGMA integrity_check;").fetchone()
            message = str(row[0]) if row else "unknown"
            return message.strip().lower() == "ok", message

    def get_journal_mode(self) -> str:
        """Return active SQLite journal mode (expected: wal)."""
        with self._lock:
            row = self.conn.execute("PRAGMA journal_mode;").fetchone()
            return str(row[0]).strip().lower() if row else "unknown"

    def load_run_history(self) -> list[dict[str, Any]]:
        """Load persisted structured run telemetry entries (oldest first)."""
        data = self._get_json_setting("run_history", [])
        return [dict(item) for item in data if isinstance(item, dict)]

    def append_run_history(
        self, entry: dict[str, Any], max_entries: int = 50
    ) -> list[dict[str, Any]]:
        """Append one run metrics entry and keep the newest max_entries records."""
        limit = max(1, int(max_entries))
        with self._lock:
            if self._closed:
                return []
            history = self.load_run_history()
            history.append(dict(entry))
            if len(history) > limit:
                history = history[-limit:]
            self._set_json_setting("run_history", history)
            return history

    # --- Permanent Offline / External-Drive Video Registry ---
    def record_offline_video(
        self,
        course_name: str,
        lesson_title: str,
        source_path: str,
        file_size_bytes: int = 0,
    ) -> None:
        """Permanently record a downloaded video so unplugging an external drive never triggers re-downloads."""
        course_norm = normalize_registry_key(course_name)
        title_norm = normalize_registry_key(lesson_title)
        if not title_norm:
            return
        now = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            if self._closed:
                return
            with self.conn:
                self.conn.execute(
                    """
                    INSERT INTO external_video_registry (
                        course_norm, title_norm, source_path, file_size_bytes, last_seen_at
                    ) VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(course_norm, title_norm) DO UPDATE SET
                        source_path = excluded.source_path,
                        file_size_bytes = CASE
                            WHEN excluded.file_size_bytes > 0 THEN excluded.file_size_bytes
                            ELSE external_video_registry.file_size_bytes
                        END,
                        last_seen_at = excluded.last_seen_at
                    """,
                    (course_norm, title_norm, str(source_path), int(file_size_bytes or 0), now),
                )

    def is_video_in_offline_registry(
        self, course_name: str, lesson_title: str
    ) -> dict[str, Any] | None:
        """Check whether a lesson video was already downloaded earlier (even if external drive is disconnected)."""
        course_norm = normalize_registry_key(course_name)
        title_norm = normalize_registry_key(lesson_title)
        if not title_norm:
            return None
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM external_video_registry WHERE course_norm = ? AND title_norm = ? LIMIT 1",
                (course_norm, title_norm),
            ).fetchone()
            if row is not None:
                return dict(row)
            if course_norm:
                candidates = self.conn.execute(
                    "SELECT * FROM external_video_registry WHERE title_norm = ?",
                    (title_norm,),
                ).fetchall()
                for cand in candidates:
                    cand_dict = dict(cand)
                    if course_norm in normalize_registry_key(cand_dict.get("source_path", "")):
                        return cand_dict
            return None

    def sync_library_roots_to_registry(
        self,
        roots: list[Path | str],
        stop_event: Any | None = None,
    ) -> int:
        """Scan connected library/external-drive roots and index all valid MP4s into the permanent registry."""
        indexed = 0
        now = datetime.now().isoformat(timespec="seconds")
        records: list[tuple[str, str, str, int, str]] = []
        skip_dirs = {
            "$recycle.bin",
            "system volume information",
            ".git",
            "node_modules",
            "__pycache__",
            ".venv",
            "venv",
        }
        for raw_root in roots:
            if stop_event is not None and stop_event.is_set():
                break
            root = Path(raw_root)
            try:
                if not root.exists() or not root.is_dir():
                    continue
                for dirpath, dirnames, filenames in os.walk(root):
                    if stop_event is not None and stop_event.is_set():
                        break
                    dirnames[:] = [
                        d for d in dirnames
                        if d.lower() not in skip_dirs and not d.startswith(".")
                    ]
                    current_dir = Path(dirpath)
                    for fname in filenames:
                        if not fname.lower().endswith(".mp4"):
                            continue
                        mp4 = current_dir / fname
                        try:
                            size = mp4.stat().st_size
                            if size <= 0:
                                continue
                        except OSError:
                            continue
                        title_norm = normalize_registry_key(mp4.stem)
                        if not title_norm:
                            continue
                        parent_name = mp4.parent.name
                        try:
                            rel_parts = mp4.relative_to(root).parts
                        except ValueError:
                            rel_parts = ()
                        if len(rel_parts) >= 4:
                            mod_idx = next(
                                (
                                    i
                                    for i in range(1, len(rel_parts) - 1)
                                    if re.match(r"^(module|week)\s*\d+", rel_parts[i], re.IGNORECASE)
                                ),
                                None,
                            )
                            course_label = (
                                rel_parts[mod_idx - 1]
                                if mod_idx is not None
                                else rel_parts[-3]
                            )
                        elif len(rel_parts) == 3:
                            course_label = rel_parts[0]
                        elif len(rel_parts) == 2:
                            course_label = (
                                root.name
                                if re.match(r"^(module|week)\s*\d+", rel_parts[0], re.IGNORECASE)
                                else rel_parts[0]
                            )
                        elif mp4.parent != root:
                            course_label = parent_name
                        else:
                            course_label = root.name
                        course_norm = normalize_registry_key(course_label)
                        records.append((course_norm, title_norm, str(mp4), size, now))
            except OSError:
                continue

        if records:
            with self._lock:
                if self._closed:
                    return 0
                with self.conn:
                    self.conn.executemany(
                        """
                        INSERT INTO external_video_registry (
                            course_norm, title_norm, source_path, file_size_bytes, last_seen_at
                        ) VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(course_norm, title_norm) DO UPDATE SET
                            source_path = excluded.source_path,
                            file_size_bytes = excluded.file_size_bytes,
                            last_seen_at = excluded.last_seen_at
                        """,
                        records,
                    )
                indexed = len(records)
        return indexed

    def count_offline_registry_videos(self) -> int:
        with self._lock:
            row = self.conn.execute("SELECT COUNT(*) AS cnt FROM external_video_registry").fetchone()
            return int(row["cnt"]) if row else 0
