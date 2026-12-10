"""Background file watcher for automatic detection of downloaded MP4 videos."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Callable

TEMP_EXTENSIONS = {".crdownload", ".part", ".tmp", ".download"}
WATCHED_EXTENSIONS = {".mp4"}
_LOGGER = logging.getLogger("coursera_study_manager")


class DownloadsWatcher:
    """Polls a directory in the background and emits stable downloaded files."""

    def __init__(
        self,
        watch_dir: Path,
        on_files_ready: Callable[[list[Path]], None],
        poll_interval: float = 2.0,
    ) -> None:
        self.watch_dir = Path(watch_dir)
        self.on_files_ready = on_files_ready
        self.poll_interval = poll_interval
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._seen_sizes: dict[Path, int] = {}
        self._processed: set[Path] = set()

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.is_running:
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)
        self._thread = None

    def scan_once(self, mark_processed: bool = True) -> list[Path]:
        """Perform a single scan pass; returns newly stabilized files."""
        if not self.watch_dir.exists() or not self.watch_dir.is_dir():
            return []

        try:
            entries = list(self.watch_dir.iterdir())
        except OSError:
            return []

        current_paths: set[Path] = set()
        ready_files: list[Path] = []
        for entry in entries:
            if not entry.is_file():
                continue
            current_paths.add(entry)
            ext = entry.suffix.lower()
            if ext in TEMP_EXTENSIONS or ext not in WATCHED_EXTENSIONS:
                continue
            if entry in self._processed:
                continue

            try:
                size = entry.stat().st_size
            except OSError:
                continue

            if size == 0:
                continue

            prev_size = self._seen_sizes.get(entry)
            if prev_size is not None and prev_size == size:
                if mark_processed:
                    self._processed.add(entry)
                self._seen_sizes.pop(entry, None)
                ready_files.append(entry)
            else:
                self._seen_sizes[entry] = size

        # Prune deleted/moved files so long-running sessions never leak memory
        for stale in list(self._seen_sizes):
            if stale not in current_paths:
                self._seen_sizes.pop(stale, None)
        self._processed.intersection_update(current_paths)

        return ready_files

    def _run(self) -> None:
        # Seed existing files on startup so we only react to newly arriving downloads
        try:
            if self.watch_dir.exists():
                for entry in self.watch_dir.iterdir():
                    if entry.is_file() and entry.suffix.lower() in WATCHED_EXTENSIONS:
                        self._processed.add(entry)
        except OSError as exc:
            _LOGGER.warning("DownloadsWatcher initial scan failed in %s: %s", self.watch_dir, exc)

        while not self._stop_event.is_set():
            ready = self.scan_once(mark_processed=False)
            if ready:
                try:
                    self.on_files_ready(ready)
                except Exception as exc:
                    _LOGGER.warning(
                        "DownloadsWatcher callback failed for %d file(s): %s",
                        len(ready),
                        exc,
                    )
                else:
                    self._processed.update(ready)
            self._stop_event.wait(self.poll_interval)
