"""Lightweight internet connectivity monitor for Offline-First operation."""

from __future__ import annotations

import socket
import threading
from typing import Callable


def check_internet(timeout: float = 4.0) -> bool:
    """Check internet connectivity via TCP handshake without heavy HTTP requests."""
    for host, port in (
        ("1.1.1.1", 443),
        ("8.8.8.8", 53),
        ("www.coursera.org", 443),
    ):
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            continue
    return False


class ConnectivityMonitor:
    """Monitors internet connectivity in the background with hysteresis for slow Wi-Fi."""

    def __init__(
        self,
        on_change: Callable[[bool], None],
        interval: float = 6.0,
        offline_threshold: int = 2,
        initial_online: bool | None = None,
    ) -> None:
        self.on_change = on_change
        self.interval = interval
        self.offline_threshold = max(1, int(offline_threshold))
        self._initial_check_pending = initial_online is None
        self.is_online = True if initial_online is None else bool(initial_online)
        self._consecutive_offline = 0
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None

    def _run(self) -> None:
        while not self._stop_event.is_set():
            current = check_internet()
            if self._initial_check_pending:
                self._initial_check_pending = False
                if not current:
                    self._consecutive_offline = self.offline_threshold
                    self.is_online = False
                    try:
                        self.on_change(False)
                    except Exception:
                        pass
                else:
                    self._consecutive_offline = 0
                    self.is_online = True
                self._stop_event.wait(self.interval)
                continue
            if current:
                self._consecutive_offline = 0
                if not self.is_online:
                    self.is_online = True
                    try:
                        self.on_change(True)
                    except Exception:
                        pass
            else:
                self._consecutive_offline += 1
                if self.is_online and self._consecutive_offline >= self.offline_threshold:
                    self.is_online = False
                    try:
                        self.on_change(False)
                    except Exception:
                        pass
            self._stop_event.wait(self.interval)
