"""Coursera Agent tab mixin with search/filter, dynamic queue badges, and tooltips."""

from __future__ import annotations

import os
import time
import tkinter as tk
from tkinter import ttk
from typing import Any

import customtkinter as ctk

from app.browser.course_discovery import DiscoveredCourse, discover_enrolled_courses
from app.diagnostics import format_health_report, run_system_health_check
from app.runtime_helpers import export_pending_manual_report, notify_run_finished
from app.ui._gui_bridge import get_messagebox, get_threading
from app.ui.theme import ToolTip


def _dispatch_ui(host: Any, callback: Any) -> None:
    """Schedule a UI callback safely from any thread, supporting SimpleNamespace test doubles."""
    safe_after = getattr(host, "_safe_after", None)
    if callable(safe_after):
        safe_after(callback)
        return
    after_fn = getattr(host, "after", None)
    if callable(after_fn):
        try:
            after_fn(0, callback)
        except (tk.TclError, RuntimeError):
            pass


def _course_selection_key(course: Any) -> str:
    url = str(getattr(course, "url", "") or "").strip().rstrip("/")
    if url:
        return url
    return str(getattr(course, "title", "") or "").strip()


def _capture_selected_course_keys(host: Any) -> set[str]:
    courses = getattr(host, "_discovered_courses", [])
    if not isinstance(courses, list):
        return set()
    listbox = getattr(host, "agent_course_listbox", None)
    prev_indices = getattr(host, "_filtered_course_indices", None)
    selected_keys: set[str] = set()
    if listbox is not None and isinstance(prev_indices, list):
        for vis_idx in listbox.curselection():
            if 0 <= vis_idx < len(prev_indices):
                orig_idx = prev_indices[vis_idx]
                if 0 <= orig_idx < len(courses):
                    key = _course_selection_key(courses[orig_idx])
                    if key:
                        selected_keys.add(key)
    return selected_keys


def _flush_debounced_logs(host: Any) -> None:
    if not getattr(host, "_pending_log_refresh", False):
        return
    host._pending_log_refresh = False
    host._last_progress_log_refresh = time.monotonic()
    if hasattr(host, "refresh_logs"):
        host.refresh_logs()


def _start_resume_checkpoint(host: Any) -> None:
    force_no_dl = bool(getattr(host, "auto_complete_only", False))
    try:
        host.agent.start_resume_from_checkpoint(
            keep_awake=host.keep_awake_var.get(),
            final_verify=host.final_verify_var.get(),
            force_no_download=force_no_dl,
        )
    except TypeError:
        host.agent.start_resume_from_checkpoint(
            keep_awake=host.keep_awake_var.get(),
            final_verify=host.final_verify_var.get(),
        )


class AgentTabMixin:
    """Mixin owning the Coursera Agent tab and browser automation controls."""

    def _dispatch_ui(self: Any, callback: Any) -> None:
        """Schedule a UI callback safely from any thread, supporting test doubles."""
        _dispatch_ui(self, callback)

    def _build_agent_tab(self: Any) -> None:
        self.tab_agent.grid_columnconfigure(0, weight=1)
        self.tab_agent.grid_rowconfigure(2, weight=1)
        self.tab_agent.grid_rowconfigure(3, weight=1)

        self._filtered_course_indices: list[int] = []
        self._tooltips: list[ToolTip] = []

        top_ctrl = ctk.CTkFrame(self.tab_agent)
        top_ctrl.grid(row=0, column=0, padx=12, pady=(10, 6), sticky="ew")

        self.connect_btn = ctk.CTkButton(
            top_ctrl, text="Open / Connect Browser", command=self._connect_coursera
        )
        self.connect_btn.pack(side="left", padx=8, pady=8)

        self.attach_btn = ctk.CTkButton(
            top_ctrl, text="Attach Open Browser (9222)", command=self._attach_open_browser
        )
        self.attach_btn.pack(side="left", padx=4, pady=8)

        self.launch_chrome_btn = ctk.CTkButton(
            top_ctrl, text="Launch Chrome (Debug)", command=self._launch_chrome_debug
        )
        self.launch_chrome_btn.pack(side="left", padx=4, pady=8)

        self.refresh_courses_btn = ctk.CTkButton(
            top_ctrl, text="Scan My Learning", command=self._refresh_coursera_courses
        )
        self.refresh_courses_btn.pack(side="left", padx=4, pady=8)

        self.logout_btn = ctk.CTkButton(
            top_ctrl,
            text="Logout / Switch Account",
            fg_color="#8a3b2c",
            hover_color="#a44a39",
            command=self._logout_coursera,
        )
        # Hide Logout / Switch Account on locked single-account client builds
        base_dir = getattr(self, "base_dir", None)
        if not (base_dir is not None and (base_dir / ".locked_client").exists()):
            self.logout_btn.pack(side="left", padx=4, pady=8)

        self.login_status_lbl = ctk.CTkLabel(
            top_ctrl, text="Status: Not Connected", text_color="#f4a261"
        )
        self.login_status_lbl.pack(side="left", padx=16, pady=8)

        agent_ctrl = ctk.CTkFrame(self.tab_agent)
        agent_ctrl.grid(row=1, column=0, padx=12, pady=6, sticky="ew")

        self.quick_guide_lbl = ctk.CTkLabel(
            agent_ctrl,
            text=(
                "Quick Guide: 1. Open/Launch Chrome -> 2. Sign in to Coursera -> "
                "3. Scan My Learning or Scan + Process All"
            ),
            text_color="#9aa5b1",
            font=ctk.CTkFont(size=11),
            anchor="w",
        )
        self.quick_guide_lbl.pack(fill="x", padx=8, pady=(6, 0))

        btn_row = ctk.CTkFrame(agent_ctrl, fg_color="transparent")
        btn_row.pack(fill="x", padx=4, pady=(4, 2))
        tools_row = ctk.CTkFrame(agent_ctrl, fg_color="transparent")
        tools_row.pack(fill="x", padx=4, pady=2)
        opt_row = ctk.CTkFrame(agent_ctrl, fg_color="transparent")
        opt_row.pack(fill="x", padx=4, pady=(2, 6))

        ctk.CTkButton(
            btn_row,
            text="Start Selected Courses" if self.auto_complete_only else "Start Processing",
            command=self._start_agent,
        ).pack(side="left", padx=4, pady=2)
        ctk.CTkButton(
            btn_row,
            text="Select All Courses",
            command=self._select_all_agent_courses,
        ).pack(side="left", padx=4, pady=2)
        self.auto_scan_btn = ctk.CTkButton(
            btn_row,
            text=(
                "Scan + Auto-Complete All Courses"
                if self.auto_complete_only
                else "Scan + Process All Courses"
            ),
            command=(
                self._auto_scan_and_complete_all_courses
                if self.auto_complete_only
                else self._auto_scan_and_process_all_courses
            ),
        )
        self.auto_scan_btn.pack(side="left", padx=4, pady=2)
        ctk.CTkButton(btn_row, text="Pause", width=75, command=self.agent.pause).pack(
            side="left", padx=4, pady=2
        )
        ctk.CTkButton(btn_row, text="Resume", width=75, command=self.agent.resume).pack(
            side="left", padx=4, pady=2
        )
        ctk.CTkButton(
            btn_row,
            text="Stop",
            width=75,
            fg_color="#9e2a2b",
            hover_color="#7a1f20",
            command=self._stop_agent,
        ).pack(side="left", padx=4, pady=2)

        self.resume_checkpoint_btn = ctk.CTkButton(
            tools_row,
            text="Resume Interrupted",
            fg_color="#d97706",
            hover_color="#b45309",
            command=self._resume_interrupted_run,
        )
        self.resume_checkpoint_btn.pack(side="left", padx=4, pady=2)
        self.retry_failed_btn = ctk.CTkButton(
            tools_row,
            text="Retry Failed Only",
            fg_color="#2b7a78",
            hover_color="#205e5c",
            command=self._retry_failed_items,
        )
        self.retry_failed_btn.pack(side="left", padx=4, pady=2)
        ctk.CTkButton(
            tools_row,
            text="Pending Quizzes Report",
            command=self._open_pending_quizzes_report,
        ).pack(side="left", padx=4, pady=2)
        self.reset_cache_btn = ctk.CTkButton(
            tools_row,
            text="Reset Cache",
            fg_color="#5c4d7d",
            hover_color="#473b61",
            command=self._reset_course_cache,
        )
        self.reset_cache_btn.pack(side="left", padx=4, pady=2)
        self.system_health_btn = ctk.CTkButton(
            tools_row,
            text="System Health",
            fg_color="#3a5a40",
            hover_color="#2d4732",
            command=self._show_system_health,
        )
        self.system_health_btn.pack(side="left", padx=4, pady=2)

        self.agent_status_lbl = ctk.CTkLabel(
            tools_row, text="Current: Idle | Completed: 0 | Failed: 0"
        )
        self.agent_status_lbl.pack(side="right", padx=12, pady=2)

        self.auto_complete_var = tk.BooleanVar(value=True)
        self.download_videos_var = tk.BooleanVar(value=not self.auto_complete_only)
        self.auto_enroll_var = tk.BooleanVar(value=True)
        self.keep_awake_var = tk.BooleanVar(value=self.db.get_setting("keep_awake", "1") == "1")
        self.alert_on_finish_var = tk.BooleanVar(
            value=self.db.get_setting("alert_on_finish", "1") == "1"
        )
        self.final_verify_var = tk.BooleanVar(
            value=self.db.get_setting("final_verify_after_run", "1") == "1"
        )
        self.auto_resume_var = tk.BooleanVar(
            value=self.db.get_setting("auto_resume_after_shutdown", "1") == "1"
        )
        if self.auto_complete_only:
            self.auto_enroll_chk = ctk.CTkCheckBox(
                opt_row,
                text="Auto-Enroll Cert Courses (Free)",
                variable=self.auto_enroll_var,
            )
            self.auto_enroll_chk.pack(side="left", padx=6, pady=2)
        else:
            ctk.CTkCheckBox(
                opt_row, text="Auto-Complete Videos (Green Check)", variable=self.auto_complete_var
            ).pack(side="left", padx=6, pady=2)

            ctk.CTkCheckBox(
                opt_row, text="Download Videos", variable=self.download_videos_var
            ).pack(side="left", padx=6, pady=2)

            self.auto_enroll_chk = ctk.CTkCheckBox(
                opt_row,
                text="Auto-Enroll Cert Courses (Free)",
                variable=self.auto_enroll_var,
            )
            self.auto_enroll_chk.pack(side="left", padx=6, pady=2)

        ctk.CTkCheckBox(
            opt_row,
            text="Keep PC Awake",
            variable=self.keep_awake_var,
            command=self._save_runtime_toggles,
        ).pack(side="left", padx=6, pady=2)
        ctk.CTkCheckBox(
            opt_row,
            text="Alert on Finish",
            variable=self.alert_on_finish_var,
            command=self._save_runtime_toggles,
        ).pack(side="left", padx=6, pady=2)
        self.final_verify_chk = ctk.CTkCheckBox(
            opt_row,
            text="Final Verify After Finish",
            variable=self.final_verify_var,
            command=self._save_runtime_toggles,
        )
        self.final_verify_chk.pack(side="left", padx=6, pady=2)
        self.auto_resume_chk = ctk.CTkCheckBox(
            opt_row,
            text="Auto-Resume After Shutdown",
            variable=self.auto_resume_var,
            command=self._save_runtime_toggles,
        )
        self.auto_resume_chk.pack(side="left", padx=6, pady=2)

        # Course search/filter bar + listbox container
        courses_frame = ctk.CTkFrame(self.tab_agent, fg_color="transparent")
        courses_frame.grid(row=2, column=0, padx=12, pady=(4, 6), sticky="nsew")
        courses_frame.grid_columnconfigure(0, weight=1)
        courses_frame.grid_rowconfigure(1, weight=1)

        filter_bar = ctk.CTkFrame(courses_frame, fg_color="transparent")
        filter_bar.grid(row=0, column=0, pady=(0, 4), sticky="ew")
        filter_bar.grid_columnconfigure(0, weight=1)

        self.agent_search_var = tk.StringVar()
        self.agent_search_var.trace_add("write", lambda *_args: self._filter_agent_courses())
        self.agent_search_entry = ctk.CTkEntry(
            filter_bar,
            textvariable=self.agent_search_var,
            placeholder_text="Search courses... (Ctrl+F)",
        )
        self.agent_search_entry.grid(row=0, column=0, padx=(0, 6), sticky="ew")

        ctk.CTkButton(
            filter_bar,
            text="Clear",
            width=70,
            command=self._clear_agent_course_filter,
        ).grid(row=0, column=1, padx=(0, 6))
        ctk.CTkButton(
            filter_bar,
            text="Clear Selection",
            width=115,
            command=self._clear_agent_course_selection,
        ).grid(row=0, column=2)

        self.agent_course_listbox = tk.Listbox(
            courses_frame,
            bg="#1e1e1e",
            fg="#ffffff",
            selectbackground="#1f6aa5",
            borderwidth=0,
            highlightthickness=0,
            font=("Segoe UI", 11),
            exportselection=False,
            selectmode=tk.EXTENDED,
            height=5,
        )
        self.agent_course_listbox.grid(row=1, column=0, sticky="nsew")

        progress_frame = ctk.CTkFrame(self.tab_agent)
        progress_frame.grid(row=3, column=0, padx=12, pady=(0, 12), sticky="nsew")
        progress_frame.grid_columnconfigure(0, weight=1)
        progress_frame.grid_rowconfigure(1, weight=1)

        ctk.CTkLabel(
            progress_frame,
            text="Live Course Progress & ETA",
            font=ctk.CTkFont(size=13, weight="bold"),
        ).grid(row=0, column=0, padx=10, pady=(6, 4), sticky="w")

        progress_cols = ("course", "status", "videos", "readings", "manual", "eta")
        self.course_progress_tree = ttk.Treeview(
            progress_frame, columns=progress_cols, show="headings", height=6
        )
        for col, text, width, anchor in [
            ("course", "Course", 340, "w"),
            ("status", "Status", 130, "center"),
            ("videos", "Videos", 100, "center"),
            ("readings", "Readings", 100, "center"),
            ("manual", "Manual Left", 100, "center"),
            ("eta", "ETA", 110, "center"),
        ]:
            self.course_progress_tree.heading(col, text=text)
            self.course_progress_tree.column(col, width=width, anchor=anchor)
        self.course_progress_tree.grid(row=1, column=0, padx=8, pady=(0, 8), sticky="nsew")

        self._tooltips.extend(
            [
                ToolTip(
                    self.attach_btn,
                    "Attach to an already running Chrome window started with --remote-debugging-port=9222.",
                ),
                ToolTip(
                    self.launch_chrome_btn,
                    "Launch Chrome with remote debugging on port 9222 so you can sign in manually.",
                ),
                ToolTip(
                    self.auto_enroll_chk,
                    "Auto-enroll in free or sponsored certificate courses. "
                    "Paid checkouts and trials are always blocked.",
                ),
                ToolTip(
                    self.final_verify_chk,
                    "Re-scan courses after completion to verify no ungraded videos or readings were missed.",
                ),
                ToolTip(
                    self.auto_resume_chk,
                    "Automatically resume a saved interrupted checkpoint run on next startup.",
                ),
                ToolTip(
                    self.reset_cache_btn,
                    "Clear completed-course cache and saved checkpoint so the next run rescans everything.",
                ),
                ToolTip(
                    self.system_health_btn,
                    "Check SQLite integrity, FFmpeg/FFprobe availability, disk space, and run telemetry.",
                ),
            ]
        )
        self._refresh_action_badges()

    def _refresh_action_badges(self: Any) -> None:
        db = getattr(self, "db", None)
        ckpt_courses = 0
        failed_count = 0
        if db is not None:
            if hasattr(db, "load_run_checkpoint"):
                ckpt = db.load_run_checkpoint()
                if isinstance(ckpt, dict):
                    queue = ckpt.get("course_queue")
                    if isinstance(queue, list) and queue:
                        completed_keys = ckpt.get("completed_course_keys")
                        completed_set = set(completed_keys) if isinstance(completed_keys, list) else set()
                        remaining = 0
                        for item in queue:
                            if isinstance(item, dict):
                                url = str(item.get("url") or "").rstrip("/")
                                slug = url.split("/learn/")[-1].split("/")[0] if "/learn/" in url else url
                                if slug not in completed_set:
                                    remaining += 1
                            else:
                                remaining += 1
                        ckpt_courses = remaining if remaining > 0 else len(queue)
                    elif ckpt.get("course_url"):
                        ckpt_courses = 1
            if hasattr(db, "load_failed_items"):
                failed = db.load_failed_items()
                if isinstance(failed, list):
                    failed_count = len(failed)

        resume_btn = getattr(self, "resume_checkpoint_btn", None)
        if resume_btn is not None:
            if ckpt_courses > 0:
                suffix = "course" if ckpt_courses == 1 else "courses"
                resume_btn.configure(text=f"Resume Interrupted ({ckpt_courses} {suffix})")
            else:
                resume_btn.configure(text="Resume Interrupted")

        retry_btn = getattr(self, "retry_failed_btn", None)
        if retry_btn is not None:
            if failed_count > 0:
                retry_btn.configure(text=f"Retry Failed Only ({failed_count})")
            else:
                retry_btn.configure(text="Retry Failed Only")

        guide_lbl = getattr(self, "quick_guide_lbl", None)
        if guide_lbl is not None:
            is_running = bool(getattr(getattr(self, "agent", None), "is_running", False))
            is_open = bool(getattr(getattr(self, "browser_session", None), "is_open", False))
            if is_running:
                guide_lbl.configure(
                    text=(
                        "Agent running... Graded quizzes, exams, peer reviews, labs & "
                        "paid checkouts are always skipped."
                    )
                )
            elif is_open:
                guide_lbl.configure(
                    text=(
                        "Connected: Select course(s) below and click Start Processing, "
                        "or click Scan + Process All Courses."
                    )
                )
            else:
                guide_lbl.configure(
                    text=(
                        "Quick Guide: 1. Open/Launch Chrome -> 2. Sign in to Coursera -> "
                        "3. Scan My Learning or Scan + Process All"
                    )
                )

    def _launch_chrome_debug(self: Any) -> None:
        ok, msg = self.browser_session.launch_chrome_for_debugging(9222)
        self.db.log_activity("INFO" if ok else "ERROR", msg)
        self.refresh_logs()
        if ok:
            self.login_status_lbl.configure(
                text="Status: Chrome launched on 9222. Log in, then click 'Attach Open Browser (9222)'.",
                text_color="#f4a261",
            )
        else:
            get_messagebox().showerror("Chrome Launch Failed", msg)

    def _stop_agent(self: Any) -> None:
        agent = getattr(self, "agent", None)
        if agent is None or not hasattr(agent, "stop"):
            return
        lbl = getattr(self, "agent_status_lbl", None)
        if lbl is not None:
            lbl.configure(text="Current: Stopping agent... | Waiting for current step")

        def worker() -> None:
            try:
                agent.stop()
            except Exception as exc:
                db = getattr(self, "db", None)
                if db is not None:
                    db.log_activity("ERROR", f"Error stopping agent: {exc}")
            finally:
                if hasattr(self, "refresh_logs"):
                    _dispatch_ui(self, self.refresh_logs)

        get_threading().Thread(target=worker, daemon=True).start()

    def _attach_open_browser(self: Any, silent_on_fail: bool = False) -> None:
        if getattr(self, "_browser_op_running", False):
            if not silent_on_fail:
                get_messagebox().showinfo(
                    "Browser Busy",
                    "Another browser connection operation is already in progress.",
                )
            return
        self._browser_op_running = True
        self.login_status_lbl.configure(text="Status: Attaching to localhost:9222...", text_color="#f4a261")

        def worker() -> None:
            try:
                ok, msg = self.browser_session.connect_existing_browser("http://localhost:9222")
                if ok:
                    _dispatch_ui(
                        self,
                        lambda m=msg: self.login_status_lbl.configure(
                            text=f"Status: {m}", text_color="#2a9d8f"
                        ),
                    )
                    _dispatch_ui(self, self._refresh_coursera_courses)
                    if hasattr(self, "_refresh_action_badges"):
                        _dispatch_ui(self, self._refresh_action_badges)
                elif silent_on_fail:
                    _dispatch_ui(
                        self,
                        lambda: self.login_status_lbl.configure(
                            text="Status: Ready — click 'Scan + Process All Courses' or 'Launch Chrome (Debug)'",
                            text_color="#f4a261",
                        ),
                    )
                else:
                    _dispatch_ui(
                        self,
                        lambda: self.login_status_lbl.configure(
                            text="Status: Attach failed", text_color="#e76f51"
                        ),
                    )
                    _dispatch_ui(self, lambda m=msg: get_messagebox().showinfo("Browser Attach", m))
            finally:
                _dispatch_ui(self, lambda: setattr(self, "_browser_op_running", False))

        get_threading().Thread(target=worker, daemon=True).start()

    def _connect_coursera(self: Any) -> None:
        if getattr(self, "_browser_op_running", False):
            get_messagebox().showinfo(
                "Browser Busy",
                "Another browser connection operation is already in progress.",
            )
            return
        self._browser_op_running = True
        self.login_status_lbl.configure(text="Status: Opening browser for manual login...", text_color="#f4a261")

        def worker() -> None:
            try:
                ok = self.browser_session.wait_for_login(
                    on_status=lambda s: _dispatch_ui(
                        self,
                        lambda msg=s: self.login_status_lbl.configure(text=f"Status: {msg}"),
                    )
                )
                if ok:
                    _dispatch_ui(
                        self,
                        lambda: self.login_status_lbl.configure(
                            text="Status: Connected (Authenticated)", text_color="#2a9d8f"
                        ),
                    )
                    _dispatch_ui(self, self._refresh_coursera_courses)
                    if hasattr(self, "_refresh_action_badges"):
                        _dispatch_ui(self, self._refresh_action_badges)
                else:
                    _dispatch_ui(
                        self,
                        lambda: self.login_status_lbl.configure(
                            text="Status: Login timed out or closed", text_color="#e76f51"
                        ),
                    )
            except Exception as exc:
                self.db.log_activity("ERROR", f"Browser login connection failed: {exc}")
                _dispatch_ui(
                    self,
                    lambda: self.login_status_lbl.configure(
                        text="Status: Login failed; check activity log", text_color="#e76f51"
                    ),
                )
                _dispatch_ui(self, self.refresh_logs)
            finally:
                _dispatch_ui(self, lambda: setattr(self, "_browser_op_running", False))

        get_threading().Thread(target=worker, daemon=True).start()

    def _logout_coursera(self: Any) -> None:
        if self.agent.is_running:
            get_messagebox().showwarning(
                "Agent Running",
                "Stop the running Coursera agent before logging out or switching accounts.",
            )
            return
        if getattr(self, "_browser_op_running", False):
            get_messagebox().showinfo(
                "Browser Busy",
                "Wait for the current browser operation to finish before logging out.",
            )
            return
        self._browser_op_running = True

        self.login_status_lbl.configure(
            text="Status: Logging out of Coursera...", text_color="#f4a261"
        )

        def worker() -> None:
            ok = False
            msg = "Logout failed"
            try:
                ok, msg = self.browser_session.logout()
            except Exception as exc:
                msg = f"Logout failed: {exc}"
            finally:
                def finish() -> None:
                    try:
                        if ok:
                            self._discovered_courses = []
                            self._filtered_course_indices = []
                            listbox = getattr(self, "agent_course_listbox", None)
                            if listbox is not None:
                                listbox.delete(0, tk.END)
                            self._clear_account_runtime_state()
                            self.login_status_lbl.configure(
                                text="Status: Logged out - sign in with another account",
                                text_color="#f4a261",
                            )
                            self.db.log_activity("AGENT", msg)
                        else:
                            self.login_status_lbl.configure(
                                text="Status: Logout failed; check activity log",
                                text_color="#e76f51",
                            )
                            self.db.log_activity("ERROR", msg)
                            get_messagebox().showerror("Logout Failed", msg)
                        self.refresh_logs()
                    finally:
                        self._browser_op_running = False

                _dispatch_ui(self, finish)

        get_threading().Thread(target=worker, daemon=True).start()

    def _clear_account_runtime_state(self: Any) -> None:
        db = getattr(self, "db", None)
        if db is not None:
            if hasattr(db, "clear_completed_course_cache"):
                db.clear_completed_course_cache()
            if hasattr(db, "clear_failed_items"):
                db.clear_failed_items()
            if hasattr(db, "save_pending_manual_items"):
                db.save_pending_manual_items([])
            if hasattr(db, "clear_run_checkpoint"):
                db.clear_run_checkpoint()
        rows = getattr(self, "_course_progress_rows", None)
        if isinstance(rows, dict):
            rows.clear()
        tree = getattr(self, "course_progress_tree", None)
        if tree is not None:
            for item in tree.get_children():
                tree.delete(item)
        if hasattr(self, "_refresh_action_badges"):
            self._refresh_action_badges()

    def _refresh_coursera_courses(self: Any) -> None:
        if getattr(self, "_agent_scan_running", False) or self.agent.is_running:
            return
        if not self.browser_session.is_open:
            get_messagebox().showinfo(
                "Not Connected",
                "Click 'Open / Connect Browser' or 'Attach Open Browser (9222)' first.",
            )
            return

        self._agent_scan_running = True
        lbl = getattr(self, "login_status_lbl", None)
        if lbl is not None:
            lbl.configure(
                text="Status: Scanning My Learning courses...",
                text_color="#f4a261",
            )

        def worker() -> None:
            try:
                def discover_courses() -> list[DiscoveredCourse]:
                    if getattr(self.browser_session, "_is_cdp", False) and not self.browser_session.is_open:
                        cdp_url = getattr(self.browser_session, "_cdp_url", None) or "http://localhost:9222"
                        connected, message = self.browser_session.connect_existing_browser(cdp_url)
                        if not connected:
                            raise RuntimeError(message)
                    page = self.browser_session.open_browser()
                    return discover_enrolled_courses(page)

                courses = self.browser_session.run_browser_task(discover_courses)
            except Exception as exc:
                self.db.log_activity("ERROR", f"Could not scan enrolled courses: {exc}")
                _dispatch_ui(
                    self,
                    lambda: self.login_status_lbl.configure(
                        text="Status: Course scan failed; check login and activity log",
                        text_color="#e76f51",
                    ),
                )
                _dispatch_ui(self, self.refresh_logs)
                return
            finally:
                _dispatch_ui(self, lambda: setattr(self, "_agent_scan_running", False))
            _dispatch_ui(self, lambda c=courses: self._populate_agent_courses(c))

        get_threading().Thread(target=worker, daemon=True).start()

    def _filter_agent_courses(self: Any, preserve_keys: set[str] | None = None) -> None:
        courses = getattr(self, "_discovered_courses", [])
        if not isinstance(courses, list):
            courses = []
        search_var = getattr(self, "agent_search_var", None)
        query = (search_var.get() if search_var is not None else "").strip().lower()

        listbox = getattr(self, "agent_course_listbox", None)
        prev_selected_keys = (
            preserve_keys
            if preserve_keys is not None
            else _capture_selected_course_keys(self)
        )

        filtered_indices = [
            idx
            for idx, course in enumerate(courses)
            if not query or query in str(getattr(course, "title", "")).lower()
        ]
        self._filtered_course_indices = filtered_indices

        if listbox is not None:
            listbox.delete(0, tk.END)
            for vis_idx, orig_idx in enumerate(filtered_indices):
                listbox.insert(tk.END, courses[orig_idx].title)
                if _course_selection_key(courses[orig_idx]) in prev_selected_keys:
                    listbox.selection_set(vis_idx)

    def _clear_agent_course_filter(self: Any) -> None:
        search_var = getattr(self, "agent_search_var", None)
        if search_var is not None:
            search_var.set("")
        if hasattr(self, "_filter_agent_courses"):
            self._filter_agent_courses()

    def _clear_agent_course_selection(self: Any) -> None:
        listbox = getattr(self, "agent_course_listbox", None)
        if listbox is not None:
            listbox.selection_clear(0, tk.END)

    def _populate_agent_courses(self: Any, courses: list[DiscoveredCourse]) -> None:
        selected_keys = _capture_selected_course_keys(self)
        self._discovered_courses = list(courses) if isinstance(courses, list) else []
        if hasattr(self, "_filter_agent_courses"):
            try:
                self._filter_agent_courses(preserve_keys=selected_keys)
            except TypeError:
                self._filter_agent_courses()
        else:
            self._filtered_course_indices = list(range(len(self._discovered_courses)))
            listbox = getattr(self, "agent_course_listbox", None)
            if listbox is not None:
                listbox.delete(0, tk.END)
                for course in self._discovered_courses:
                    listbox.insert(tk.END, course.title)

        db = getattr(self, "db", None)
        if db is not None:
            db.log_activity(
                "AGENT",
                f"My Learning scan found {len(self._discovered_courses)} in-progress course(s).",
            )
        status = (
            f"Status: Found {len(self._discovered_courses)} in-progress course(s); "
            "select course(s) and click Start Processing"
            if self._discovered_courses
            else "Status: No in-progress courses found; verify your Coursera sign-in"
        )
        lbl = getattr(self, "login_status_lbl", None)
        if lbl is not None:
            lbl.configure(
                text=status,
                text_color="#2a9d8f" if self._discovered_courses else "#f4a261",
            )
        if hasattr(self, "refresh_logs"):
            self.refresh_logs()

    def _start_agent(self: Any) -> None:
        listbox = getattr(self, "agent_course_listbox", None)
        sel = listbox.curselection() if listbox is not None else ()
        if not sel:
            get_messagebox().showinfo(
                "Select Course",
                "Please select one or more enrolled courses from the list.",
            )
            return
        discovered = getattr(self, "_discovered_courses", [])
        filtered = getattr(self, "_filtered_course_indices", None)
        if isinstance(filtered, list):
            courses = [
                discovered[filtered[idx]]
                for idx in sel
                if 0 <= idx < len(filtered) and 0 <= filtered[idx] < len(discovered)
            ]
        else:
            courses = [
                discovered[idx]
                for idx in sel
                if 0 <= idx < len(discovered)
            ]
        if not courses:
            get_messagebox().showinfo(
                "Select Course",
                "Please select one or more enrolled courses from the list.",
            )
            return
        self.agent.start(
            courses,
            auto_complete_videos=True if self.auto_complete_only else self.auto_complete_var.get(),
            download_videos=False if self.auto_complete_only else self.download_videos_var.get(),
            auto_enroll=self.auto_enroll_var.get(),
            keep_awake=self.keep_awake_var.get(),
            final_verify=self.final_verify_var.get(),
        )

    def _save_runtime_toggles(self: Any) -> None:
        self.db.set_setting("keep_awake", "1" if self.keep_awake_var.get() else "0")
        self.db.set_setting("alert_on_finish", "1" if self.alert_on_finish_var.get() else "0")
        self.db.set_setting("final_verify_after_run", "1" if self.final_verify_var.get() else "0")
        self.db.set_setting(
            "auto_resume_after_shutdown", "1" if self.auto_resume_var.get() else "0"
        )

    def _reset_course_cache(self: Any) -> None:
        if self.agent.is_running:
            get_messagebox().showwarning(
                "Agent Running",
                "Stop the running Coursera agent before resetting the course cache.",
            )
            return
        cleared = self.db.clear_completed_course_cache()
        if hasattr(self.db, "clear_run_checkpoint"):
            self.db.clear_run_checkpoint()
        self.db.log_activity(
            "AGENT",
            f"Reset completed-course cache and checkpoint ({cleared} cached course(s) cleared).",
        )
        lbl = getattr(self, "login_status_lbl", None)
        if lbl is not None:
            lbl.configure(
                text=f"Status: Cleared {cleared} cached completed course(s); next run will rescan all.",
                text_color="#8ecae6",
            )
        if hasattr(self, "_refresh_action_badges"):
            self._refresh_action_badges()
        if hasattr(self, "refresh_logs"):
            self.refresh_logs()

    def _show_system_health(self: Any) -> None:
        if getattr(self, "_health_check_running", False):
            return
        self._health_check_running = True
        btn = getattr(self, "system_health_btn", None)
        if btn is not None:
            btn.configure(state="disabled")

        def worker() -> None:
            try:
                health = run_system_health_check(self.base_dir, self.db, self.library_root)
                history = (
                    self.db.load_run_history()
                    if hasattr(self.db, "load_run_history")
                    else []
                )
                report = format_health_report(health, history)
                self.db.log_activity(
                    "AGENT",
                    f"System health check: {'HEALTHY' if health['overall_ok'] else 'DEGRADED'}",
                )
            except Exception as exc:
                err_msg = str(exc)

                def on_err() -> None:
                    self._health_check_running = False
                    if btn is not None:
                        btn.configure(state="normal")
                    get_messagebox().showerror("System Health Failed", err_msg)

                _dispatch_ui(self, on_err)
                return

            def on_done() -> None:
                self._health_check_running = False
                if btn is not None:
                    btn.configure(state="normal")
                if hasattr(self, "refresh_logs"):
                    self.refresh_logs()
                get_messagebox().showinfo("System Health & Run Telemetry", report)

            _dispatch_ui(self, on_done)

        get_threading().Thread(target=worker, daemon=True).start()

    def _open_pending_quizzes_report(self: Any) -> None:
        items = self.db.load_pending_manual_items()
        if not items:
            get_messagebox().showinfo(
                "Pending Quizzes Report",
                "No pending manual quizzes or assignments recorded yet. Run a course scan first.",
            )
            return
        html_path, _csv_path = export_pending_manual_report(items, self.base_dir / "reports")
        self.db.log_activity("AGENT", f"Opened pending manual quizzes report: {html_path}")
        if hasattr(self, "refresh_logs"):
            self.refresh_logs()
        try:
            os.startfile(html_path)
        except OSError as exc:
            get_messagebox().showerror("Open Report Failed", f"Could not open {html_path}:\n{exc}")

    def _retry_failed_items(self: Any) -> None:
        if (
            self.agent.is_running
            or getattr(self, "_agent_scan_running", False)
            or getattr(self, "_browser_op_running", False)
        ):
            get_messagebox().showwarning(
                "Agent Running",
                "Wait for the current Coursera batch or browser operation to finish before retrying failed items.",
            )
            return
        failed = self.db.load_failed_items()
        if not failed:
            get_messagebox().showinfo(
                "Retry Failed Only",
                "No failed items are saved from previous runs.",
            )
            return

        if self.browser_session.is_open:
            self.agent.start_retry_failed_items(keep_awake=self.keep_awake_var.get())
            return

        self._browser_op_running = True
        self.login_status_lbl.configure(
            text="Status: Connecting to Chrome to retry failed items...",
            text_color="#f4a261",
        )

        def worker() -> None:
            try:
                ok, msg = self.browser_session.connect_existing_browser("http://localhost:9222")
                if ok:
                    _dispatch_ui(
                        self,
                        lambda: self.agent.start_retry_failed_items(
                            keep_awake=self.keep_awake_var.get()
                        ),
                    )
                else:
                    _dispatch_ui(
                        self,
                        lambda: self.login_status_lbl.configure(
                            text="Status: Chrome not connected for failed retry",
                            text_color="#e76f51",
                        ),
                    )
                    _dispatch_ui(
                        self,
                        lambda detail=msg: get_messagebox().showinfo(
                            "Browser Not Connected",
                            f"Connect Chrome first (Launch Chrome / Attach 9222) to retry "
                            f"{len(failed)} failed item(s).\n\n{detail}",
                        ),
                    )
            finally:
                _dispatch_ui(self, lambda: setattr(self, "_browser_op_running", False))

        get_threading().Thread(target=worker, daemon=True).start()

    def _on_course_stats(self: Any, stats: dict) -> None:
        if not hasattr(self, "course_progress_tree"):
            return
        title = str(stats.get("course_title") or "Unknown")
        values = (
            title,
            str(stats.get("status") or "Running"),
            f"{stats.get('videos_done', 0)}/{stats.get('videos_total', 0)}",
            f"{stats.get('readings_done', 0)}/{stats.get('readings_total', 0)}",
            str(stats.get("manual_left", 0)),
            str(stats.get("eta_text") or "--"),
        )
        row_id = self._course_progress_rows.get(title)
        if row_id and self.course_progress_tree.exists(row_id):
            self.course_progress_tree.item(row_id, values=values)
        else:
            self._course_progress_rows[title] = self.course_progress_tree.insert(
                "", tk.END, values=values
            )

    def _select_all_agent_courses(self: Any) -> None:
        listbox = getattr(self, "agent_course_listbox", None)
        if listbox is not None and listbox.size() > 0:
            listbox.selection_set(0, tk.END)

    def _resume_interrupted_run(self: Any) -> None:
        if self.agent.is_running or getattr(self, "_agent_scan_running", False):
            get_messagebox().showwarning(
                "Agent Running",
                "Wait for the current Coursera batch to finish before resuming.",
            )
            return
        ckpt = (
            self.db.load_run_checkpoint()
            if hasattr(self.db, "load_run_checkpoint")
            else None
        )
        if not isinstance(ckpt, dict) or not (ckpt.get("course_queue") or ckpt.get("course_url")):
            get_messagebox().showinfo(
                "Resume Interrupted",
                "No interrupted run checkpoint is saved right now.",
            )
            return

        if self.browser_session.is_open:
            _start_resume_checkpoint(self)
            return

        self._agent_scan_running = True
        self.auto_scan_btn.configure(state="disabled")
        self.login_status_lbl.configure(
            text="Status: Connecting to Chrome to resume interrupted run from checkpoint...",
            text_color="#f4a261",
        )

        def worker() -> None:
            try:
                connected, _ = self.browser_session.connect_existing_browser("http://localhost:9222")
                if not connected:
                    launched, message = self.browser_session.launch_chrome_for_debugging(9222)
                    if not launched:
                        _dispatch_ui(
                            self,
                            lambda detail=message: self._finish_auto_start_for_login(False, detail),
                        )
                        return
                    _dispatch_ui(
                        self,
                        lambda: self.login_status_lbl.configure(
                            text="Status: Chrome opened; sign in to Coursera to resume from checkpoint...",
                            text_color="#f4a261",
                        ),
                    )
                    deadline = time.monotonic() + 30
                    while time.monotonic() < deadline:
                        time.sleep(1)
                        connected, _ = self.browser_session.connect_existing_browser(
                            "http://localhost:9222"
                        )
                        if connected:
                            break
                    if not connected:
                        _dispatch_ui(
                            self,
                            lambda: self._finish_auto_start_for_login(
                                False,
                                "Chrome opened, but the app could not connect to it. Click 'Resume Interrupted' again.",
                            ),
                        )
                        return
                if not self.browser_session.wait_for_login(
                    on_status=lambda status: _dispatch_ui(
                        self,
                        lambda message=status: self.login_status_lbl.configure(
                            text=f"Status: {message}",
                            text_color="#f4a261",
                        ),
                    )
                ):
                    _dispatch_ui(
                        self,
                        lambda: self._finish_auto_start_for_login(
                            False,
                            "Coursera sign-in was not detected within five minutes. "
                            "Sign in, then click 'Resume Interrupted'.",
                        ),
                    )
                    return
            except Exception as exc:
                error_type = type(exc).__name__
                _dispatch_ui(
                    self,
                    lambda error=error_type: self._finish_auto_start_for_login(
                        False, f"Could not connect to Coursera browser ({error})."
                    ),
                )
                return

            def start_resumed_agent() -> None:
                self.auto_scan_btn.configure(state="normal")
                try:
                    _start_resume_checkpoint(self)
                finally:
                    self._agent_scan_running = False

            _dispatch_ui(self, start_resumed_agent)

        get_threading().Thread(target=worker, daemon=True).start()

    def _auto_scan_and_download_google_it_support(self: Any) -> None:
        self._auto_scan_and_run(all_courses=False)

    def _auto_scan_and_process_all_courses(self: Any) -> None:
        self._auto_scan_and_run(all_courses=True)

    def _auto_scan_and_complete_all_courses(self: Any) -> None:
        self._auto_scan_and_run(all_courses=True)

    def _auto_scan_and_run(self: Any, all_courses: bool = False) -> None:
        if self.agent.is_running or getattr(self, "_agent_scan_running", False):
            return
        self._agent_scan_running = True
        self.auto_scan_btn.configure(state="disabled")
        self.login_status_lbl.configure(
            text=(
                "Status: Connecting to Chrome and scanning My Learning courses..."
                if all_courses
                else "Status: Connecting to Chrome and scanning for Google IT Support..."
            ),
            text_color="#f4a261",
        )

        # Snapshot Tkinter BooleanVars on the main thread before starting worker.
        run_auto_complete = (
            (True if self.auto_complete_only else self.auto_complete_var.get())
            if all_courses
            else self.auto_complete_var.get()
        )
        run_download_videos = (
            (False if self.auto_complete_only else self.download_videos_var.get())
            if all_courses
            else self.download_videos_var.get()
        )
        run_auto_enroll = self.auto_enroll_var.get()
        run_keep_awake = self.keep_awake_var.get()
        run_final_verify = self.final_verify_var.get()

        def worker() -> None:
            try:
                if not self.browser_session.is_open:
                    connected, _ = self.browser_session.connect_existing_browser(
                        "http://localhost:9222"
                    )
                    if not connected:
                        launched, message = self.browser_session.launch_chrome_for_debugging(9222)
                        if not launched:
                            _dispatch_ui(
                                self,
                                lambda detail=message: self._finish_auto_start_for_login(
                                    False, detail
                                ),
                            )
                            return
                        _dispatch_ui(
                            self,
                            lambda: self.login_status_lbl.configure(
                                text="Status: Chrome opened; sign in to Coursera in that window...",
                                text_color="#f4a261",
                            ),
                        )
                        deadline = time.monotonic() + 30
                        while time.monotonic() < deadline:
                            time.sleep(1)
                            connected, _ = self.browser_session.connect_existing_browser(
                                "http://localhost:9222"
                            )
                            if connected:
                                break
                        if not connected:
                            _dispatch_ui(
                                self,
                                lambda: self._finish_auto_start_for_login(
                                    False,
                                    "Chrome opened, but the app could not connect to it. Try the button again.",
                                ),
                            )
                            return

                if not self.browser_session.wait_for_login(
                    on_status=lambda status: _dispatch_ui(
                        self,
                        lambda message=status: self.login_status_lbl.configure(
                            text=f"Status: {message}",
                            text_color="#f4a261",
                        ),
                    )
                ):
                    _dispatch_ui(
                        self,
                        lambda: self._finish_auto_start_for_login(
                            False,
                            "Coursera sign-in was not detected within five minutes. Sign in, then try again.",
                        ),
                    )
                    return
            except Exception as exc:
                error_type = type(exc).__name__
                _dispatch_ui(
                    self,
                    lambda error=error_type: self._finish_auto_start_for_login(
                        False, f"Could not connect to Coursera browser ({error})."
                    ),
                )
                return

            def start_scanned_agent() -> None:
                self.auto_scan_btn.configure(state="normal")
                try:
                    if all_courses:
                        self.agent.start_all_enrolled_courses(
                            auto_complete_videos=run_auto_complete,
                            download_videos=run_download_videos,
                            auto_enroll=run_auto_enroll,
                            keep_awake=run_keep_awake,
                            final_verify=run_final_verify,
                        )
                    else:
                        self.agent.start_google_it_support_courses(
                            auto_complete_videos=run_auto_complete,
                            download_videos=run_download_videos,
                            auto_enroll=run_auto_enroll,
                            keep_awake=run_keep_awake,
                            final_verify=run_final_verify,
                        )
                finally:
                    self._agent_scan_running = False

            _dispatch_ui(self, start_scanned_agent)

        get_threading().Thread(target=worker, daemon=True).start()

    def _finish_auto_start_for_login(self: Any, launched: bool, message: str) -> None:
        self._agent_scan_running = False
        self.auto_scan_btn.configure(state="normal")
        self.db.log_activity("INFO" if launched else "ERROR", message)
        self.login_status_lbl.configure(
            text=(
                "Status: Chrome opened. Sign in once; the course scan will then continue."
                if launched
                else "Status: Chrome connection failed; check the activity log."
            ),
            text_color="#f4a261" if launched else "#e76f51",
        )
        self.refresh_logs()

    def _on_agent_progress(self: Any, _msg: str) -> None:
        self.agent_status_lbl.configure(
            text=(
                f"{self.agent.current_course} > {self.agent.current_module} > {self.agent.current_lesson} | "
                f"Completed: {self.agent.completed_count} | Failed: {self.agent.failed_count}"
            )
        )
        if hasattr(self, "_refresh_action_badges"):
            self._refresh_action_badges()
        now = time.monotonic()
        last_refresh = float(getattr(self, "_last_progress_log_refresh", 0.0) or 0.0)
        if now - last_refresh >= 0.75:
            self._last_progress_log_refresh = now
            self._pending_log_refresh = False
            if hasattr(self, "refresh_logs"):
                self.refresh_logs()
        elif not getattr(self, "_pending_log_refresh", False):
            self._pending_log_refresh = True
            after_fn = getattr(self, "after", None)
            if callable(after_fn):
                try:
                    after_fn(750, lambda: _flush_debounced_logs(self))
                except (tk.TclError, RuntimeError):
                    self._pending_log_refresh = False

    def _on_agent_finished(self: Any) -> None:
        self._last_progress_log_refresh = 0.0
        self._pending_log_refresh = False
        self._on_agent_progress("Done")
        self.refresh_courses()
        self.refresh_stats()
        if hasattr(self, "_refresh_action_badges"):
            self._refresh_action_badges()
        stop_event = getattr(self.agent, "_stop_event", None)
        was_stopped = bool(stop_event and stop_event.is_set())
        alert_var = getattr(self, "alert_on_finish_var", None)
        play_alert = True if alert_var is None else bool(alert_var.get())
        if not was_stopped:
            notify_run_finished(play_sound=play_alert)
        if getattr(self, "_close_after_agent_stops", False):
            _dispatch_ui(self, self._on_close)
