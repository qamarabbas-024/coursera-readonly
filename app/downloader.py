"""Authorized Download Manager for Universal Coursera Study Manager V2."""

from __future__ import annotations

import re
import shutil
import threading
import time
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

import requests

from app.database import Database
from app.security import redact_sensitive

_CONTENT_RANGE_416_RE = re.compile(r"^bytes\s+\*/(\d+)$", re.IGNORECASE)
_CONTENT_RANGE_206_RE = re.compile(r"^bytes\s+(\d+)-(\d+)/(\d+|\*)$", re.IGNORECASE)


def _is_plausible_media_part(part_path: Path) -> bool:
    """Reject empty or obvious HTML/error text payloads in a partial file."""
    try:
        with part_path.open("rb") as fh:
            head = fh.read(128).lstrip().lower()
    except OSError:
        return False
    if not head:
        return False
    if head.startswith((b"<html", b"<!doctype", b"<?xml", b'{"error', b"error:")):
        return False
    return True


def check_coursera_official_api() -> tuple[bool, str]:
    """
    Report official Coursera bulk-download API availability.
    Coursera does not provide a public, DRM-free bulk-download API for arbitrary
    course videos. Users must use officially authorized download links.
    """
    return (
        False,
        "Coursera does not provide a public bulk-download API. "
        "You can queue officially authorized direct media URLs below, "
        "or use the File Organizer / Downloads Watcher for browser-downloaded files.",
    )


class DownloadManager:
    """Manages resumable, retry-capable authorized HTTP downloads in the background."""

    def __init__(
        self,
        db: Database,
        on_update: Callable[[], None] | None = None,
        max_retries: int = 3,
    ) -> None:
        self.db = db
        self.on_update = on_update
        self.max_retries = max_retries
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        self._pause_event.clear()
        if self.is_running:
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._worker, daemon=True)
        self._thread.start()

    def pause(self) -> None:
        self._pause_event.set()
        self.db.log_activity("INFO", "Download Manager paused.")
        if self.on_update:
            self.on_update()

    def resume(self) -> None:
        self._pause_event.clear()
        for item in self.db.list_download_items():
            if item["status"] == "paused":
                self.db.update_download_item(item["id"], "queued", error_message=None)
        self.db.log_activity("INFO", "Download Manager resumed.")
        if not self.is_running:
            self.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._pause_event.clear()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)
        self._thread = None

    def retry_failed(self) -> int:
        items = self.db.list_download_items()
        count = 0
        for item in items:
            if item["status"] in ("failed", "paused"):
                self.db.update_download_item(item["id"], "queued", error_message=None)
                count += 1
        if count:
            self.db.log_activity("INFO", f"Re-queued {count} failed/paused download(s).")
            if self.on_update:
                self.on_update()
        return count

    def _worker(self) -> None:
        while not self._stop_event.is_set():
            if self._pause_event.is_set():
                time.sleep(0.5)
                continue

            items = [i for i in self.db.list_download_items() if i["status"] == "queued"]
            if not items:
                break

            item = items[-1]  # oldest queued item
            self._download_item(item)
            if self.on_update:
                self.on_update()

    def _download_item(self, item: dict) -> None:
        item_id = item["id"]
        url = str(item.get("url") or "").strip()
        parsed = urlsplit(url)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            self.db.update_download_item(
                item_id,
                "failed",
                error_message="Blocked unsupported download URL scheme (only http/https allowed).",
            )
            self.db.log_activity("ERROR", f"Blocked unsupported URL scheme for {item['title']}")
            return
        dest = Path(item["dest_path"])
        part_dest = dest.with_suffix(dest.suffix + ".part")
        dest.parent.mkdir(parents=True, exist_ok=True)

        try:
            if shutil.disk_usage(dest.parent).free < 100 * 1024 * 1024:
                self.db.update_download_item(item_id, "failed", error_message="Insufficient disk space (< 100 MB).")
                self.db.log_activity("ERROR", f"Disk full / low space for {item['title']}")
                return
        except OSError:
            pass

        restarted_from_zero = False
        attempt = 0
        while attempt < self.max_retries:
            attempt += 1
            if self._stop_event.is_set():
                self.db.update_download_item(item_id, "paused")
                return

            try:
                existing_size = part_dest.stat().st_size if part_dest.exists() else 0
            except OSError:
                existing_size = 0
            headers = {"Range": f"bytes={existing_size}-"} if existing_size > 0 else {}

            try:
                self.db.update_download_item(item_id, "downloading", progress_bytes=existing_size)
                with requests.get(url, headers=headers, stream=True, timeout=20) as resp:
                    if resp.status_code == 416 and part_dest.exists():
                        content_range = str(resp.headers.get("Content-Range") or "").strip()
                        m416 = _CONTENT_RANGE_416_RE.match(content_range)
                        total_416 = int(m416.group(1)) if m416 else -1
                        if (
                            existing_size > 0
                            and total_416 == existing_size
                            and _is_plausible_media_part(part_dest)
                        ):
                            part_dest.replace(dest)
                            self.db.update_download_item(
                                item_id,
                                "completed",
                                progress_bytes=existing_size,
                                total_bytes=existing_size,
                            )
                            self.db.log_activity("DOWNLOAD", f"Completed: {item['title']}")
                            return
                        part_dest.unlink(missing_ok=True)
                        if not restarted_from_zero:
                            restarted_from_zero = True
                            attempt -= 1
                            continue
                        raise requests.RequestException(
                            f"HTTP 416 Content-Range mismatch ({content_range or 'missing'} vs {existing_size} bytes)."
                        )

                    resp.raise_for_status()
                    try:
                        content_len = int(resp.headers.get("Content-Length") or 0)
                    except ValueError:
                        content_len = 0

                    if resp.status_code == 206:
                        content_range = str(resp.headers.get("Content-Range") or "").strip()
                        m206 = _CONTENT_RANGE_206_RE.match(content_range)
                        if not m206 or int(m206.group(1)) != existing_size:
                            part_dest.unlink(missing_ok=True)
                            if not restarted_from_zero:
                                restarted_from_zero = True
                                attempt -= 1
                                continue
                            raise requests.RequestException(
                                f"HTTP 206 Content-Range mismatch ({content_range or 'missing'} vs offset {existing_size})."
                            )
                        range_end = int(m206.group(2))
                        range_total_raw = m206.group(3)
                        if range_total_raw != "*":
                            total_bytes = int(range_total_raw)
                        elif content_len > 0:
                            total_bytes = existing_size + content_len
                        else:
                            total_bytes = range_end + 1
                        mode = "ab"
                        downloaded = existing_size
                    else:
                        total_bytes = content_len
                        mode = "wb"
                        downloaded = 0

                    last_report_bytes = downloaded
                    last_report_time = time.monotonic()
                    with part_dest.open(mode) as f:
                        for chunk in resp.iter_content(chunk_size=1024 * 64):
                            if self._stop_event.is_set() or self._pause_event.is_set():
                                self.db.update_download_item(
                                    item_id, "paused", progress_bytes=downloaded, total_bytes=total_bytes
                                )
                                return
                            if chunk:
                                f.write(chunk)
                                downloaded += len(chunk)
                                now_mono = time.monotonic()
                                if (downloaded - last_report_bytes) >= 512 * 1024 or (
                                    now_mono - last_report_time
                                ) >= 0.5:
                                    self.db.update_download_item(
                                        item_id,
                                        "downloading",
                                        progress_bytes=downloaded,
                                        total_bytes=total_bytes,
                                    )
                                    if self.on_update:
                                        self.on_update()
                                    last_report_bytes = downloaded
                                    last_report_time = now_mono

                    if downloaded == 0:
                        raise requests.RequestException("Downloaded 0 bytes.")
                    if total_bytes > 0 and downloaded != total_bytes:
                        if downloaded > total_bytes:
                            part_dest.unlink(missing_ok=True)
                        raise requests.RequestException(
                            f"Incomplete download: received {downloaded} of {total_bytes} bytes."
                        )
                    part_dest.replace(dest)
                    self.db.update_download_item(
                        item_id, "completed", progress_bytes=downloaded, total_bytes=total_bytes
                    )
                    self.db.log_activity("DOWNLOAD", f"Completed: {item['title']}")
                    return

            except (requests.RequestException, OSError) as exc:
                if attempt < self.max_retries:
                    time.sleep(1.5 * attempt)
                    continue
                safe_err = redact_sensitive(str(exc))
                self.db.update_download_item(item_id, "failed", error_message=safe_err)
                self.db.log_activity("ERROR", f"Download failed ({item['title']}): {safe_err}")
                return
