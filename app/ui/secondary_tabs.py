"""Download Manager, Activity Logs, and Settings tab mixin."""

from __future__ import annotations

import os
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from typing import Any
from urllib.parse import urlparse

import customtkinter as ctk

from app.database import sanitize_filename
from app.downloader import check_coursera_official_api
from app.security import redact_sensitive
from app.ui._gui_bridge import get_filedialog, get_messagebox
from app.ui.theme import format_size


def _query_logs_for_level(db: Any, level_filter: str, default_limit: int) -> list[dict[str, Any]]:
    sql_level = None if level_filter in ("", "ALL") else level_filter
    limit = default_limit if sql_level is None else 500
    try:
        logs = db.list_logs(limit=limit, level=sql_level)
    except TypeError:
        logs = db.list_logs(limit=limit)
    if not isinstance(logs, list):
        return []
    if sql_level is not None:
        logs = [
            entry
            for entry in logs
            if str(entry.get("level", "")).upper() == sql_level
        ]
    return logs


class SecondaryTabsMixin:
    """Mixin owning the Download Manager, Activity Logs, and Settings tabs."""

    def _build_downloads_tab(self: Any) -> None:
        self.tab_downloads.grid_columnconfigure(0, weight=1)
        self.tab_downloads.grid_rowconfigure(2, weight=1)

        _, api_msg = check_coursera_official_api()
        ctk.CTkLabel(
            self.tab_downloads,
            text=api_msg,
            wraplength=1050,
            justify="left",
            text_color="#cccccc",
            font=ctk.CTkFont(size=12),
        ).grid(row=0, column=0, padx=12, pady=(10, 6), sticky="w")

        ctrl_frame = ctk.CTkFrame(self.tab_downloads)
        ctrl_frame.grid(row=1, column=0, padx=12, pady=6, sticky="ew")
        ctrl_frame.grid_columnconfigure(1, weight=1)

        self.dl_title_entry = ctk.CTkEntry(ctrl_frame, placeholder_text="Lesson Title", width=220)
        self.dl_title_entry.grid(row=0, column=0, padx=6, pady=8)

        self.dl_url_entry = ctk.CTkEntry(
            ctrl_frame, placeholder_text="Authorized Direct Media URL (https://...)"
        )
        self.dl_url_entry.grid(row=0, column=1, padx=6, pady=8, sticky="ew")

        ctk.CTkButton(ctrl_frame, text="Add to Queue", width=110, command=self._add_download).grid(
            row=0, column=2, padx=6, pady=8
        )

        btn_row = ctk.CTkFrame(ctrl_frame, fg_color="transparent")
        btn_row.grid(row=1, column=0, columnspan=3, padx=6, pady=(0, 8), sticky="w")
        ctk.CTkButton(btn_row, text="Start", width=80, command=self.download_manager.start).pack(
            side="left", padx=4
        )
        ctk.CTkButton(btn_row, text="Pause", width=80, command=self.download_manager.pause).pack(
            side="left", padx=4
        )
        ctk.CTkButton(btn_row, text="Resume", width=80, command=self.download_manager.resume).pack(
            side="left", padx=4
        )
        ctk.CTkButton(btn_row, text="Stop", width=80, command=self.download_manager.stop).pack(
            side="left", padx=4
        )
        ctk.CTkButton(
            btn_row, text="Retry Failed", width=100, command=self.download_manager.retry_failed
        ).pack(side="left", padx=4)

        dl_cols = ("id", "title", "status", "progress", "error")
        self.dl_tree = ttk.Treeview(self.tab_downloads, columns=dl_cols, show="headings")
        for col, text, width, anchor in [
            ("id", "ID", 45, "center"),
            ("title", "Title", 320, "w"),
            ("status", "Status", 100, "center"),
            ("progress", "Downloaded", 130, "e"),
            ("error", "Details", 380, "w"),
        ]:
            self.dl_tree.heading(col, text=text)
            self.dl_tree.column(col, width=width, anchor=anchor)
        self.dl_tree.grid(row=2, column=0, padx=12, pady=(6, 12), sticky="nsew")

    def _build_logs_tab(self: Any) -> None:
        self.tab_logs.grid_columnconfigure(0, weight=1)
        self.tab_logs.grid_rowconfigure(1, weight=1)

        ctrl = ctk.CTkFrame(self.tab_logs, fg_color="transparent")
        ctrl.grid(row=0, column=0, padx=12, pady=8, sticky="ew")

        ctk.CTkButton(ctrl, text="Refresh Logs", width=120, command=self.refresh_logs).pack(
            side="left", padx=(0, 8)
        )
        ctk.CTkLabel(ctrl, text="Level:").pack(side="left", padx=(4, 4))
        self.log_level_filter = ctk.CTkOptionMenu(
            ctrl,
            values=["ALL", "AGENT", "DOWNLOAD", "IMPORT", "WARNING", "ERROR"],
            width=120,
            command=lambda _choice: self.refresh_logs(),
        )
        self.log_level_filter.set("ALL")
        self.log_level_filter.pack(side="left", padx=(0, 12))

        ctk.CTkButton(
            ctrl, text="Open Logs Folder", width=140, command=self._open_logs_folder
        ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            ctrl,
            text="Export Logs",
            width=120,
            fg_color="#2b7a78",
            hover_color="#205e5c",
            command=self._export_logs,
        ).pack(side="left")

        self.log_box = ctk.CTkTextbox(self.tab_logs, state="disabled")
        self.log_box.grid(row=1, column=0, padx=12, pady=(0, 12), sticky="nsew")

    def _build_settings_tab(self: Any) -> None:
        self.tab_settings.grid_columnconfigure(1, weight=1)

        dl_frame = ctk.CTkFrame(self.tab_settings, fg_color="transparent")
        dl_frame.grid_columnconfigure(0, weight=1)
        self.set_dl_dir = ctk.CTkEntry(dl_frame)
        self.set_dl_dir.insert(0, str(self.download_dir))
        self.set_dl_dir.grid(row=0, column=0, padx=(0, 8), sticky="ew")
        ctk.CTkButton(
            dl_frame, text="Browse...", width=95, command=self._browse_download_dir
        ).grid(row=0, column=1)

        lib_frame = ctk.CTkFrame(self.tab_settings, fg_color="transparent")
        lib_frame.grid_columnconfigure(0, weight=1)
        self.set_lib_dir = ctk.CTkEntry(lib_frame)
        self.set_lib_dir.insert(0, str(self.library_root))
        self.set_lib_dir.grid(row=0, column=0, padx=(0, 8), sticky="ew")
        ctk.CTkButton(
            lib_frame, text="Browse...", width=95, command=self._browse_library_dir
        ).grid(row=0, column=1)

        self.set_lang = ctk.CTkEntry(self.tab_settings)
        self.set_lang.insert(0, self.db.get_setting("preferred_language", "en"))
        quality_options = [
            "Highest available",
            "2160p",
            "1440p",
            "1080p",
            "720p",
            "480p",
            "360p",
            "240p",
        ]
        self.set_quality = ctk.CTkOptionMenu(self.tab_settings, values=quality_options)
        saved_quality = self.db.get_setting("preferred_quality", "Highest available")
        self.set_quality.set("Highest available" if saved_quality == "max" else saved_quality)
        self.set_dup = ctk.CTkOptionMenu(
            self.tab_settings, values=["skip", "keep_highest_quality"]
        )
        self.set_dup.set(self.db.get_setting("duplicate_handling", "skip"))

        rows = [
            ("Downloads Directory:", dl_frame),
            ("Library Directory:", lib_frame),
            ("Preferred Language:", self.set_lang),
            ("Preferred Quality:", self.set_quality),
            ("Duplicate Handling:", self.set_dup),
        ]
        for idx, (label, widget) in enumerate(rows):
            ctk.CTkLabel(self.tab_settings, text=label).grid(
                row=idx, column=0, padx=16, pady=10, sticky="w"
            )
            widget.grid(row=idx, column=1, padx=16, pady=10, sticky="ew")

        ctk.CTkButton(self.tab_settings, text="Save Settings", command=self._save_settings).grid(
            row=len(rows), column=1, padx=16, pady=16, sticky="w"
        )

    def refresh_logs(self: Any) -> None:
        filter_widget = getattr(self, "log_level_filter", None)
        level_filter = (
            str(filter_widget.get()).strip().upper() if filter_widget is not None else "ALL"
        )
        logs = _query_logs_for_level(self.db, level_filter, default_limit=100)

        log_box = getattr(self, "log_box", None)
        if log_box is None:
            return
        log_box.configure(state="normal")
        log_box.delete("1.0", tk.END)
        for entry in reversed(logs):
            log_box.insert(
                tk.END, f"[{entry['timestamp']}] [{entry['level']}] {entry['message']}\n"
            )
        log_box.see(tk.END)
        log_box.configure(state="disabled")

    def _open_logs_folder(self: Any) -> None:
        logs_dir = self.base_dir / "logs"
        try:
            logs_dir.mkdir(parents=True, exist_ok=True)
            os.startfile(logs_dir)
        except OSError as exc:
            get_messagebox().showerror(
                "Open Logs Folder Failed", f"Could not open {logs_dir}:\n{exc}"
            )

    def _export_logs(self: Any) -> None:
        default_name = f"coursera_logs_{time.strftime('%Y%m%d_%H%M%S')}.log"
        dest = get_filedialog().asksaveasfilename(
            title="Export Activity Logs",
            defaultextension=".log",
            initialfile=default_name,
            filetypes=[("Log files", "*.log"), ("Text files", "*.txt"), ("All files", "*.*")],
        )
        if not dest:
            return

        filter_widget = getattr(self, "log_level_filter", None)
        level_filter = (
            str(filter_widget.get()).strip().upper() if filter_widget is not None else "ALL"
        )
        logs = _query_logs_for_level(self.db, level_filter, default_limit=500)

        lines = [
            redact_sensitive(f"[{entry['timestamp']}] [{entry['level']}] {entry['message']}")
            for entry in reversed(logs)
        ]
        payload = ("\n".join(lines) + "\n") if lines else ""
        try:
            Path(dest).write_text(payload, encoding="utf-8")
        except OSError as exc:
            get_messagebox().showerror("Export Logs Failed", f"Could not write {dest}:\n{exc}")
            return

        self.db.log_activity("INFO", f"Exported {len(logs)} log entry(ies) to {dest}")
        if hasattr(self, "refresh_logs"):
            self.refresh_logs()
        get_messagebox().showinfo(
            "Export Logs", f"Exported {len(logs)} log entry(ies) to:\n{dest}"
        )

    def refresh_downloads(self: Any) -> None:
        if self.auto_complete_only or not hasattr(self, "dl_tree"):
            return
        for item in self.dl_tree.get_children():
            self.dl_tree.delete(item)
        for item in self.db.list_download_items():
            self.dl_tree.insert(
                "",
                tk.END,
                values=(
                    item["id"],
                    item["title"],
                    item["status"],
                    format_size(item["progress_bytes"]),
                    item["error_message"] or "",
                ),
            )

    def _refresh_after_download(self: Any) -> None:
        self.refresh_downloads()
        self.refresh_logs()

    def _add_download(self: Any) -> None:
        title = self.dl_title_entry.get().strip()
        url = self.dl_url_entry.get().strip()
        if not title or not url:
            get_messagebox().showinfo(
                "Missing Info", "Enter both a Lesson Title and an Authorized URL."
            )
            return
        parsed = urlparse(url)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
            get_messagebox().showerror(
                "Invalid URL",
                "Enter a valid http:// or https:// direct media URL.",
            )
            return
        dest = self.download_dir / f"{sanitize_filename(title)}.mp4"
        self.db.add_download_item(title=title, url=url, dest_path=str(dest))
        self.db.log_activity("INFO", f"Queued download: {title}")
        self.dl_title_entry.delete(0, tk.END)
        self.dl_url_entry.delete(0, tk.END)
        self.refresh_downloads()
        self.refresh_logs()

    def _browse_download_dir(self: Any) -> None:
        current = self.set_dl_dir.get().strip() or str(getattr(self, "download_dir", ""))
        chosen = get_filedialog().askdirectory(
            title="Select Downloads Directory", initialdir=current or None
        )
        if chosen:
            self.set_dl_dir.delete(0, tk.END)
            self.set_dl_dir.insert(0, chosen)

    def _browse_library_dir(self: Any) -> None:
        current = self.set_lib_dir.get().strip() or str(getattr(self, "library_root", ""))
        chosen = get_filedialog().askdirectory(
            title="Select Library Directory", initialdir=current or None
        )
        if chosen:
            self.set_lib_dir.delete(0, tk.END)
            self.set_lib_dir.insert(0, chosen)

    def _save_settings(self: Any) -> None:
        dl_raw = self.set_dl_dir.get().strip()
        lib_raw = self.set_lib_dir.get().strip()
        if not dl_raw or not lib_raw:
            get_messagebox().showerror(
                "Invalid Settings",
                "Downloads Directory and Library Directory cannot be empty.",
            )
            return

        new_dl_dir = Path(dl_raw)
        new_lib_dir = Path(lib_raw)
        try:
            new_lib_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            get_messagebox().showerror(
                "Invalid Library Directory",
                f"Could not create or access Library Directory '{new_lib_dir}':\n{exc}",
            )
            return

        old_dl_dir = getattr(self, "download_dir", None)
        self.download_dir = new_dl_dir
        self.library_root = new_lib_dir

        self.db.set_setting("download_dir", str(self.download_dir))
        self.db.set_setting("library_dir", str(self.library_root))
        self.db.set_setting("preferred_language", self.set_lang.get().strip() or "en")
        self.db.set_setting("preferred_quality", self.set_quality.get())
        self.db.set_setting("duplicate_handling", self.set_dup.get())

        agent = getattr(self, "agent", None)
        if agent is not None and not getattr(agent, "is_running", False):
            agent.library_root = self.library_root

        watcher = getattr(self, "watcher", None)
        if (
            watcher is not None
            and getattr(watcher, "is_running", False)
            and old_dl_dir != self.download_dir
        ):
            if hasattr(self, "_stop_watcher"):
                self._stop_watcher()
            if hasattr(self, "_start_watcher"):
                self._start_watcher()

        self.db.log_activity("INFO", "Saved application settings.")
        if hasattr(self, "refresh_stats"):
            self.refresh_stats()
        if hasattr(self, "refresh_logs"):
            self.refresh_logs()
        get_messagebox().showinfo("Settings", "Settings saved.")
