"""CustomTkinter desktop GUI for Universal Coursera Study Manager V2."""

from __future__ import annotations

import json
import shutil
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox
from typing import Any

import customtkinter as ctk

from app.browser.course_discovery import DiscoveredCourse
from app.browser.coursera_agent import CourseraAutonomousAgent
from app.browser.session_manager import BrowserSessionManager
from app.connectivity import ConnectivityMonitor
from app.database import Database
from app.downloader import DownloadManager
from app.ui._gui_bridge import get_messagebox
from app.ui.agent_tab import AgentTabMixin
from app.ui.library_tab import LibraryTabMixin
from app.ui.secondary_tabs import SecondaryTabsMixin
from app.ui.theme import configure_treeview_style, format_duration, format_size
from app.watcher import DownloadsWatcher

__all__ = ["CourseraStudyManagerApp", "filedialog", "format_duration", "format_size", "messagebox", "threading"]

ctk.set_appearance_mode("Dark")
ctk.set_default_color_theme("blue")


class CourseraStudyManagerApp(LibraryTabMixin, AgentTabMixin, SecondaryTabsMixin, ctk.CTk):
    """Main desktop application window for V2."""

    def __init__(
        self,
        base_dir: Path | None = None,
        auto_scan_google_it_support: bool = False,
        auto_complete_only: bool = False,
        manual: bool = False,
    ) -> None:
        super().__init__()
        self.db: Database | None = None
        self.browser_session: BrowserSessionManager | None = None
        self.connectivity: ConnectivityMonitor | None = None
        self.watcher: DownloadsWatcher | None = None
        self.download_manager: DownloadManager | None = None

        try:
            self.base_dir = base_dir or Path(__file__).resolve().parent.parent
            self.auto_complete_only = auto_complete_only
            self.manual = bool(manual)
            self.db = Database(self.base_dir / "coursera_manager.db")

            default_lib = str(self.base_dir / "Library")
            default_dl = str(Path.home() / "Downloads")
            self.library_root = Path(self.db.get_setting("library_dir", default_lib))
            self.library_root.mkdir(parents=True, exist_ok=True)
            self.download_dir = Path(self.db.get_setting("download_dir", default_dl))

            self.title(
                "Coursera Auto-Complete Engine (No Downloads)"
                if self.auto_complete_only
                else "Universal Coursera Study Manager V2"
            )
            self.geometry("1160x660")
            self.minsize(960, 580)
            self.after(50, self._bring_window_front)

            self.selected_course_id: int | None = None
            self.selected_module_id: int | None = None
            self._courses_cache: list[dict] = []
            self._modules_cache: list[dict] = []
            self._agent_scan_running = False
            self._browser_op_running = False
            self._reverify_running = False
            self._health_check_running = False
            self._agent_paused_by_net = False
            self._dl_paused_by_net = False
            self._last_progress_log_refresh = 0.0
            self._pending_log_refresh = False
            self._course_progress_rows: dict[str, str] = {}
            self._filtered_course_indices: list[int] = []

            self.download_manager = DownloadManager(
                db=self.db,
                on_update=lambda: self._safe_after(self._refresh_after_download),
            )
            self.browser_session = BrowserSessionManager(self.base_dir / "browser_profile")
            self._discovered_courses: list[DiscoveredCourse] = []
            self.agent = CourseraAutonomousAgent(
                db=self.db,
                session=self.browser_session,
                library_root=self.library_root,
                staging_dir=self.base_dir / "staging_downloads",
                on_progress=lambda msg: self._safe_after(lambda m=msg: self._on_agent_progress(m)),
                on_finished=lambda: self._safe_after(self._on_agent_finished),
                on_courses_discovered=lambda c: self._safe_after(lambda d=c: self._populate_agent_courses(d)),
                extra_library_roots=self._resolve_extra_library_roots(),
                on_course_stats=lambda st: self._safe_after(lambda p=st: self._on_course_stats(p)),
                report_dir=self.base_dir / "reports",
            )

            self.connectivity = ConnectivityMonitor(
                on_change=lambda online: self._safe_after(lambda o=online: self._on_connectivity_change(o))
            )
            self.connectivity.start()

            self._build_ui()
            self._bind_shortcuts()
            self.refresh_courses()
            self.refresh_stats()
            self.refresh_logs()
            self.refresh_downloads()

            if not self.auto_complete_only and self.db.get_setting("auto_organize", "1") == "1":
                self._start_watcher()

            self._init_startup_mode(auto_scan_google_it_support)
            self.protocol("WM_DELETE_WINDOW", self._on_close)
        except Exception:
            self._cleanup_failed_init()
            raise

    def _cleanup_failed_init(self) -> None:
        for attr, method in (
            ("connectivity", "stop"), ("watcher", "stop"),
            ("download_manager", "stop"), ("browser_session", "close"), ("db", "close"),
        ):
            obj = getattr(self, attr, None)
            if obj is not None:
                try:
                    getattr(obj, method)()
                except Exception:
                    pass
        try:
            self.destroy()
        except Exception:
            pass

    def _resolve_extra_library_roots(self) -> list[Path]:
        defaults = [
            Path("D:/Library"),
            Path("D:/Coursera"),
            Path("D:/Google IT Support"),
            self.base_dir / "Library",
            self.base_dir / "Library" / "Google IT Support",
        ]
        raw = self.db.get_setting("extra_library_roots", "") if self.db is not None else ""
        configured: list[Path] = []
        if isinstance(raw, str) and raw.strip():
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    for entry in parsed:
                        text = str(entry or "").strip()
                        if text:
                            configured.append(Path(text))
            except (ValueError, TypeError):
                pass
        merged: list[Path] = []
        seen: set[str] = set()
        for root in [*configured, *defaults]:
            key = str(root).casefold()
            if key not in seen:
                seen.add(key)
                merged.append(root)
        return merged

    def _init_startup_mode(self, auto_scan_google_it_support: bool) -> None:
        assert self.db is not None and self.connectivity is not None
        if not self.connectivity.is_online:
            self.tabs.set("Coursera Agent" if self.auto_complete_only else "Library & Organizer")
            self.db.log_activity("INFO", "Started in Offline Mode (no internet detected).")
            self.refresh_logs()
            return

        self.tabs.set("Coursera Agent")
        saved_ckpt = self.db.load_run_checkpoint() if hasattr(self.db, "load_run_checkpoint") else None
        has_ckpt = bool(
            isinstance(saved_ckpt, dict)
            and (saved_ckpt.get("course_queue") or saved_ckpt.get("course_url"))
        )
        auto_resume = self.db.get_setting("auto_resume_after_shutdown", "1") == "1"
        ckpt_label = "checkpoint"
        if has_ckpt and isinstance(saved_ckpt, dict):
            parts = (
                saved_ckpt.get("course_title"),
                saved_ckpt.get("module_name"),
                saved_ckpt.get("lesson_title"),
            )
            ckpt_label = " > ".join(str(p).strip() for p in parts if str(p or "").strip()) or "checkpoint"

        if getattr(self, "manual", False):
            if has_ckpt:
                self.login_status_lbl.configure(
                    text=f"Status: Manual mode — saved checkpoint ({ckpt_label}) ready",
                    text_color="#f4a261",
                )
            else:
                self.login_status_lbl.configure(
                    text="Status: Manual mode — click 'Open / Connect Browser' or 'Attach Open Browser (9222)'",
                    text_color="#f4a261",
                )
            return

        if self.auto_complete_only:
            ckpt_has_downloads = bool(
                isinstance(saved_ckpt, dict) and saved_ckpt.get("download_videos", False)
            )
            if has_ckpt and ckpt_has_downloads:
                self.db.log_activity(
                    "INFO",
                    "Skipped auto-resuming download-mode checkpoint in auto-complete-only mode.",
                )
                self.refresh_logs()
                self.after(1000, self._auto_scan_and_complete_all_courses)
            else:
                self.after(
                    1000,
                    self._resume_interrupted_run
                    if (has_ckpt and auto_resume)
                    else self._auto_scan_and_complete_all_courses,
                )
        elif auto_scan_google_it_support:
            self.after(1000, self._auto_scan_and_download_google_it_support)
        elif has_ckpt and isinstance(saved_ckpt, dict):
            if auto_resume:
                self.login_status_lbl.configure(
                    text=f"Status: Auto-resuming interrupted run ({ckpt_label})...", text_color="#f4a261"
                )
                self.after(1000, self._resume_interrupted_run)
            else:
                self.login_status_lbl.configure(
                    text=f"Status: Interrupted run saved ({ckpt_label}) — click 'Resume Interrupted' to continue",
                    text_color="#f4a261",
                )
                self.after(500, lambda: self._attach_open_browser(silent_on_fail=True))
        else:
            self.after(500, lambda: self._attach_open_browser(silent_on_fail=True))

    def _safe_after(self, callback: Any) -> None:
        """Schedule a UI callback safely, ignoring TclError/RuntimeError during shutdown."""
        try:
            if self.winfo_exists():
                self.after(0, callback)
        except (tk.TclError, RuntimeError):
            pass

    def _build_ui(self) -> None:
        configure_treeview_style()
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        top_bar = ctk.CTkFrame(self, height=56, corner_radius=8)
        top_bar.grid(row=0, column=0, sticky="ew", padx=12, pady=(12, 6))
        top_bar.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            top_bar,
            text=(
                "Coursera Auto-Complete Engine (No Downloads)"
                if self.auto_complete_only
                else "Universal Coursera Study Manager V2"
            ),
            font=ctk.CTkFont(size=18, weight="bold"),
        ).grid(row=0, column=0, padx=16, pady=12, sticky="w")

        self.stats_lbl = ctk.CTkLabel(
            top_bar,
            text=(
                "Mode: Videos + Readings + Dialogues + Ungraded Apps (No Downloads)"
                if self.auto_complete_only
                else "Courses: 0 | Modules: 0 | Videos: 0 | Completed: 0 | Missing Sub/Txt: 0 | Storage: 0.0 MB"
            ),
            font=ctk.CTkFont(size=13),
        )
        self.stats_lbl.grid(row=0, column=1, padx=16, pady=12, sticky="e")

        self.tabs = ctk.CTkTabview(self)
        self.tabs.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 12))

        if self.auto_complete_only:
            self.tab_agent = self.tabs.add("Coursera Agent")
            self.tab_logs = self.tabs.add("Activity Logs")
            self._build_agent_tab()
            self._build_logs_tab()
        else:
            for attr, title, builder in (
                ("tab_library", "Library & Organizer", self._build_library_tab),
                ("tab_verify", "Verification Report", self._build_verify_tab),
                ("tab_agent", "Coursera Agent", self._build_agent_tab),
                ("tab_downloads", "Download Manager", self._build_downloads_tab),
                ("tab_logs", "Activity Logs", self._build_logs_tab),
                ("tab_settings", "Settings", self._build_settings_tab),
            ):
                setattr(self, attr, self.tabs.add(title))
                builder()

    def _bind_shortcuts(self) -> None:
        bindings = (
            ("<F5>", self._on_shortcut_refresh), ("<Control-r>", self._on_shortcut_refresh),
            ("<Control-R>", self._on_shortcut_refresh), ("<Control-f>", self._on_shortcut_focus_search),
            ("<Control-F>", self._on_shortcut_focus_search), ("<Control-l>", self._on_shortcut_open_logs),
            ("<Control-L>", self._on_shortcut_open_logs), ("<F1>", self._show_quick_help),
        )
        for seq, handler in bindings:
            self.bind(seq, handler)

    def _is_text_input_focused(self, event: tk.Event | None = None) -> bool:
        widget = getattr(event, "widget", None)
        if widget is None:
            try:
                widget = self.focus_get()
            except (tk.TclError, RuntimeError):
                return False
        if widget is None:
            return False
        if isinstance(widget, (tk.Entry, tk.Text)):
            return True
        try:
            return widget.winfo_class() in {"Entry", "TEntry", "Text"}
        except (tk.TclError, RuntimeError):
            return False

    def _on_shortcut_refresh(self, event: tk.Event | None = None) -> str | None:
        if event is not None:
            keysym = str(getattr(event, "keysym", ""))
            state = getattr(event, "state", 0)
            has_ctrl = isinstance(state, int) and bool(state & 0x4)
            if keysym != "F5" and not has_ctrl and self._is_text_input_focused(event):
                return None

        if hasattr(self, "refresh_stats"):
            self.refresh_stats()
        tabs = getattr(self, "tabs", None)
        current_tab = tabs.get() if tabs is not None else ""
        if current_tab == "Coursera Agent":
            if getattr(getattr(self, "browser_session", None), "is_open", False):
                if hasattr(self, "_refresh_coursera_courses"):
                    self._refresh_coursera_courses()
            else:
                for fn in ("_filter_agent_courses", "_refresh_action_badges", "refresh_logs"):
                    if hasattr(self, fn):
                        getattr(self, fn)()
            return "break"

        tab_refreshes = {
            "Library & Organizer": ("refresh_courses", "refresh_modules", "refresh_lessons"),
            "Verification Report": ("refresh_verification_report",),
            "Download Manager": ("refresh_downloads",),
            "Activity Logs": ("refresh_logs",),
        }
        for fn in tab_refreshes.get(current_tab, ("refresh_logs",)):
            if hasattr(self, fn):
                getattr(self, fn)()
        return "break"

    def _on_shortcut_focus_search(self, _event: tk.Event | None = None) -> str:
        tabs = getattr(self, "tabs", None)
        if tabs is not None:
            tabs.set("Coursera Agent")
        entry = getattr(self, "agent_search_entry", None)
        if entry is not None:
            entry.focus_set()
        return "break"

    def _on_shortcut_open_logs(self, _event: tk.Event | None = None) -> str:
        tabs = getattr(self, "tabs", None)
        if tabs is not None:
            tabs.set("Activity Logs")
        if hasattr(self, "refresh_logs"):
            self.refresh_logs()
        return "break"

    def _show_quick_help(self, _event: tk.Event | None = None) -> str:
        help_text = (
            "Workflow:\n"
            "1. Click 'Open / Connect Browser' or 'Launch Chrome (Debug)' (port 9222).\n"
            "2. Sign in to Coursera manually in the browser window.\n"
            "3. Click 'Scan My Learning' or 'Scan + Process All Courses'.\n\n"
            "Keyboard Shortcuts:\n"
            "  F5 / Ctrl+R : Refresh active tab view & stats\n"
            "  Ctrl+F      : Focus Coursera course search box\n"
            "  Ctrl+L      : Switch to Activity Logs tab\n"
            "  F1          : Show this Quick Help & Safety Boundaries\n\n"
            "Strict Safety Boundaries:\n"
            "• Never automates, solves, or submits graded assignments, quizzes, exams, "
            "peer reviews, graded labs, or discussion prompts.\n"
            "• Never confirms paid checkouts, credit card prompts, or paid trials.\n"
            "• Never stores Coursera passwords or bypasses login/DRM/CAPTCHAs."
        )
        get_messagebox().showinfo("Quick Help & Safety Boundaries", help_text)
        return "break"

    def _bring_window_front(self) -> None:
        try:
            self.deiconify()
            self.lift()
            self.focus_force()
        except Exception:
            pass

    def refresh_stats(self) -> None:
        assert self.connectivity is not None and self.db is not None
        net_str = "ONLINE" if self.connectivity.is_online else "OFFLINE"
        if self.auto_complete_only:
            self.stats_lbl.configure(
                text=(
                    f"[{net_str}]  Mode: Auto-Complete Only "
                    "(Videos, Readings, Dialogues, Ungraded Apps | No Downloads)"
                )
            )
        else:
            s = self.db.get_library_stats()
            try:
                free_gb = shutil.disk_usage(self.library_root).free / (1024**3)
                free_str = f"{free_gb:.1f} GB"
            except OSError:
                free_str = "N/A"
            self.stats_lbl.configure(
                text=(
                    f"[{net_str}]  Courses: {s['total_courses']} | Modules: {s['total_modules']} | "
                    f"Videos: {s['total_videos']} | Completed: {s['completed_lessons']} | "
                    f"Missing Sub/Txt: {s['missing_files']} | Used: {format_size(s['total_bytes'])} | Free: {free_str}"
                )
            )
        if hasattr(self, "_refresh_action_badges"):
            self._refresh_action_badges()

    def _on_connectivity_change(self, is_online: bool) -> None:
        dl = getattr(self, "download_manager", None)
        if not is_online:
            agent_pause_ev = getattr(self.agent, "_pause_event", None)
            dl_pause_ev = getattr(dl, "_pause_event", None) if dl is not None else None
            self._agent_paused_by_net = False
            self._dl_paused_by_net = False
            if self.agent.is_running and not (agent_pause_ev and agent_pause_ev.is_set()):
                self.agent.pause()
                self._agent_paused_by_net = True
            if dl is not None and dl.is_running and not (dl_pause_ev and dl_pause_ev.is_set()):
                dl.pause()
                self._dl_paused_by_net = True
            self._paused_by_connectivity = self._agent_paused_by_net or self._dl_paused_by_net
            if self.db is not None:
                self.db.log_activity(
                    "WARNING",
                    "Internet connection lost. Network tasks paused; Offline Library remains active.",
                )
        elif getattr(self, "_paused_by_connectivity", False):
            self._paused_by_connectivity = False
            if getattr(self, "_agent_paused_by_net", False) and self.agent.is_running:
                self.agent.resume()
            if getattr(self, "_dl_paused_by_net", False) and dl is not None:
                dl.resume()
            self._agent_paused_by_net = False
            self._dl_paused_by_net = False
            if self.db is not None:
                self.db.log_activity("INFO", "Internet connection restored; auto-resumed paused network tasks.")
        elif self.db is not None:
            self.db.log_activity("INFO", "Internet connection restored.")
        self.refresh_stats()
        self.refresh_logs()

    def _on_close(self) -> None:
        agent = getattr(self, "agent", None)
        if (
            agent is not None
            and getattr(agent, "is_running", False)
            and not getattr(self, "_close_after_agent_stops", False)
        ):
            should_stop = get_messagebox().askyesno(
                "Coursera download in progress",
                "A Coursera batch is active. Stop it and keep this window open until "
                "the current download work has stopped? An interrupted video may need "
                "to be downloaded again when you restart.",
            )
            if not should_stop:
                return

        if agent is not None and hasattr(agent, "stop"):
            agent.stop()
        if agent is not None and getattr(agent, "is_running", False):
            self._close_after_agent_stops = True
            get_messagebox().showinfo(
                "Download is stopping",
                "The agent is still finishing its current browser operation. This window "
                "will stay open so the browser and database are not closed underneath it. "
                "Wait until the agent is idle, then close the app again.",
            )
            return

        self._close_after_agent_stops = False
        guard = getattr(agent, "_keep_awake_guard", None)
        if guard is not None:
            try:
                guard.release()
            except Exception:
                pass
        for attr, method in (
            ("connectivity", "stop"),
            ("_stop_watcher", None),
            ("browser_session", "close"),
            ("download_manager", "stop"),
            ("db", "close"),
            ("destroy", None),
        ):
            obj = getattr(self, attr, None)
            if obj is not None:
                try:
                    getattr(obj, method)() if method else obj()
                except Exception:
                    pass
