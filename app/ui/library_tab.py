"""Library & Organizer and Verification Report tab mixin."""

from __future__ import annotations

import os
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from typing import TYPE_CHECKING, Any

import customtkinter as ctk

from app.ffprobe_checker import probe_video
from app.organizer import import_files_to_module
from app.ui._gui_bridge import get_filedialog, get_messagebox, get_threading
from app.ui.theme import format_duration, format_size
from app.watcher import DownloadsWatcher

if TYPE_CHECKING:
    from typing import Protocol

    class _LibraryHost(Protocol):
        tab_library: Any
        tab_verify: Any
        db: Any
        library_root: Path
        download_dir: Path
        auto_complete_only: bool
        selected_course_id: int | None
        selected_module_id: int | None
        _courses_cache: list[dict]
        _modules_cache: list[dict]
        watcher: DownloadsWatcher | None
        agent: Any

        def after(self, ms: int, func: Any = None, *args: Any) -> str: ...
        def refresh_stats(self) -> None: ...
        def refresh_logs(self) -> None: ...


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


class LibraryTabMixin:
    """Mixin owning the Library & Organizer and Verification Report tabs."""

    def _dispatch_ui(self: Any, callback: Any) -> None:
        """Schedule a UI callback safely from any thread, supporting test doubles."""
        _dispatch_ui(self, callback)

    def _build_library_tab(self: Any) -> None:
        self.tab_library.grid_columnconfigure(1, weight=1)
        self.tab_library.grid_rowconfigure(0, weight=1)

        sidebar = ctk.CTkFrame(self.tab_library, width=290, corner_radius=8)
        sidebar.grid(row=0, column=0, sticky="nsew", padx=(4, 6), pady=4)
        sidebar.grid_rowconfigure(1, weight=1)
        sidebar.grid_rowconfigure(4, weight=1)
        sidebar.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(sidebar, text="Courses", font=ctk.CTkFont(size=14, weight="bold")).grid(
            row=0, column=0, padx=12, pady=(10, 4), sticky="w"
        )
        self.course_listbox = tk.Listbox(
            sidebar,
            bg="#1e1e1e",
            fg="#ffffff",
            selectbackground="#1f6aa5",
            borderwidth=0,
            highlightthickness=0,
            font=("Segoe UI", 10),
            exportselection=False,
        )
        self.course_listbox.grid(row=1, column=0, padx=12, pady=4, sticky="nsew")
        self.course_listbox.bind("<<ListboxSelect>>", self._on_course_select)

        course_btns = ctk.CTkFrame(sidebar, fg_color="transparent")
        course_btns.grid(row=2, column=0, padx=12, pady=(2, 10), sticky="ew")
        course_btns.grid_columnconfigure((0, 1, 2), weight=1)
        ctk.CTkButton(course_btns, text="+ Add", width=70, command=self._add_course).grid(row=0, column=0, padx=2)
        ctk.CTkButton(course_btns, text="Edit", width=70, command=self._edit_course).grid(row=0, column=1, padx=2)
        ctk.CTkButton(
            course_btns,
            text="Delete",
            width=70,
            fg_color="#9e2a2b",
            hover_color="#7a1f20",
            command=self._delete_course,
        ).grid(row=0, column=2, padx=2)

        ctk.CTkLabel(sidebar, text="Modules", font=ctk.CTkFont(size=14, weight="bold")).grid(
            row=3, column=0, padx=12, pady=(6, 4), sticky="w"
        )
        self.module_listbox = tk.Listbox(
            sidebar,
            bg="#1e1e1e",
            fg="#ffffff",
            selectbackground="#1f6aa5",
            borderwidth=0,
            highlightthickness=0,
            font=("Segoe UI", 10),
            exportselection=False,
        )
        self.module_listbox.grid(row=4, column=0, padx=12, pady=4, sticky="nsew")
        self.module_listbox.bind("<<ListboxSelect>>", self._on_module_select)

        module_btns = ctk.CTkFrame(sidebar, fg_color="transparent")
        module_btns.grid(row=5, column=0, padx=12, pady=(2, 12), sticky="ew")
        module_btns.grid_columnconfigure((0, 1, 2), weight=1)
        ctk.CTkButton(module_btns, text="+ Add", width=70, command=self._add_module).grid(row=0, column=0, padx=2)
        ctk.CTkButton(module_btns, text="Edit", width=70, command=self._edit_module).grid(row=0, column=1, padx=2)
        ctk.CTkButton(
            module_btns,
            text="Delete",
            width=70,
            fg_color="#9e2a2b",
            hover_color="#7a1f20",
            command=self._delete_module,
        ).grid(row=0, column=2, padx=2)

        main_area = ctk.CTkFrame(self.tab_library, corner_radius=8)
        main_area.grid(row=0, column=1, sticky="nsew", padx=(6, 4), pady=4)
        main_area.grid_rowconfigure(1, weight=1)
        main_area.grid_columnconfigure(0, weight=1)

        action_bar = ctk.CTkFrame(main_area, fg_color="transparent")
        action_bar.grid(row=0, column=0, padx=12, pady=10, sticky="ew")

        self.import_files_btn = ctk.CTkButton(
            action_bar, text="Import Files (MP4 / VTT / TXT)", command=self._import_files
        )
        self.import_files_btn.pack(side="left", padx=(0, 8))

        self.import_folder_btn = ctk.CTkButton(
            action_bar, text="Import Folder", command=self._import_folder
        )
        self.import_folder_btn.pack(side="left", padx=(0, 8))

        self.watcher_var = tk.BooleanVar(value=self.db.get_setting("auto_organize", "1") == "1")
        self.watcher_switch = ctk.CTkSwitch(
            action_bar, text="Auto-Watch MP4 Downloads", variable=self.watcher_var, command=self._toggle_watcher
        )
        self.watcher_switch.pack(side="left", padx=12)

        ctk.CTkButton(
            action_bar,
            text="Open Output Folder",
            fg_color="#2b7a78",
            hover_color="#205e5c",
            command=self._open_output_folder,
        ).pack(side="right")

        tree_frame = ctk.CTkFrame(main_area)
        tree_frame.grid(row=1, column=0, padx=12, pady=(0, 12), sticky="nsew")
        tree_frame.grid_rowconfigure(0, weight=1)
        tree_frame.grid_columnconfigure(0, weight=1)

        columns = ("num", "title", "resolution", "duration", "vtt", "txt", "size", "status")
        self.lessons_tree = ttk.Treeview(tree_frame, columns=columns, show="headings")
        for col, text, width, anchor in [
            ("num", "#", 45, "center"),
            ("title", "Lesson Title", 320, "w"),
            ("resolution", "Quality", 75, "center"),
            ("duration", "Duration", 75, "center"),
            ("vtt", "VTT", 50, "center"),
            ("txt", "TXT", 50, "center"),
            ("size", "Size", 85, "e"),
            ("status", "Status", 85, "center"),
        ]:
            self.lessons_tree.heading(col, text=text)
            self.lessons_tree.column(col, width=width, anchor=anchor)
        self.lessons_tree.grid(row=0, column=0, sticky="nsew")

    def _build_verify_tab(self: Any) -> None:
        self.tab_verify.grid_columnconfigure(0, weight=1)
        self.tab_verify.grid_rowconfigure(1, weight=1)

        ctrl = ctk.CTkFrame(self.tab_verify, fg_color="transparent")
        ctrl.grid(row=0, column=0, padx=12, pady=8, sticky="ew")
        ctk.CTkButton(ctrl, text="Re-Verify All Videos", command=self._reverify_all_videos).pack(side="left", padx=4)
        ctk.CTkButton(ctrl, text="Refresh Report", command=self.refresh_verification_report).pack(side="left", padx=4)

        cols = ("title", "size", "duration", "res", "vcodec", "acodec", "audio", "decode", "status")
        self.verify_tree = ttk.Treeview(self.tab_verify, columns=cols, show="headings")
        for col, text, width, anchor in [
            ("title", "Lesson Title", 280, "w"),
            ("size", "Size", 80, "e"),
            ("duration", "Duration", 75, "center"),
            ("res", "Resolution", 80, "center"),
            ("vcodec", "Video Codec", 85, "center"),
            ("acodec", "Audio Codec", 85, "center"),
            ("audio", "Audio", 75, "center"),
            ("decode", "Decode Test", 85, "center"),
            ("status", "Status", 90, "center"),
        ]:
            self.verify_tree.heading(col, text=text)
            self.verify_tree.column(col, width=width, anchor=anchor)
        self.verify_tree.grid(row=1, column=0, padx=12, pady=(0, 12), sticky="nsew")
        self.refresh_verification_report()

    def refresh_verification_report(self: Any) -> None:
        if self.auto_complete_only or not hasattr(self, "verify_tree"):
            return
        for item in self.verify_tree.get_children():
            self.verify_tree.delete(item)
        for lesson in self.db.list_all_lessons():
            self.verify_tree.insert(
                "",
                tk.END,
                values=(
                    lesson["title"],
                    format_size(lesson["file_size_bytes"]),
                    format_duration(lesson.get("duration_seconds", 0.0)),
                    lesson["resolution"],
                    lesson.get("video_codec") or "-",
                    lesson.get("audio_codec") or "-",
                    "OK" if lesson.get("has_audio") else "Missing",
                    "PASS" if lesson.get("decode_ok") else "FAIL",
                    lesson["status"],
                ),
            )

    def _reverify_all_videos(self: Any) -> None:
        if getattr(self, "_reverify_running", False):
            return
        self._reverify_running = True

        def worker() -> None:
            try:
                for lesson in self.db.list_all_lessons():
                    res = probe_video(lesson["video_path"], full_decode=True)
                    self.db.update_lesson_verification(
                        lesson_id=lesson["id"],
                        status=res.status,
                        resolution=res.resolution,
                        video_codec=res.video_codec,
                        audio_codec=res.audio_codec,
                        has_audio=res.has_audio,
                        decode_ok=res.decode_ok,
                    )
            except Exception as exc:
                self.db.log_activity("ERROR", f"Re-verify failed: {exc}")
                _dispatch_ui(self, self.refresh_logs)
            finally:
                _dispatch_ui(self, lambda: setattr(self, "_reverify_running", False))
                _dispatch_ui(self, self.refresh_verification_report)
                _dispatch_ui(self, self.refresh_stats)

        get_threading().Thread(target=worker, daemon=True).start()

    def refresh_courses(self: Any) -> None:
        if self.auto_complete_only or not hasattr(self, "course_listbox"):
            return
        self._courses_cache = self.db.list_courses()
        self.course_listbox.delete(0, tk.END)
        for course in self._courses_cache:
            self.course_listbox.insert(tk.END, course["name"])
        if not self._courses_cache:
            self.selected_course_id = None
            self.refresh_modules()

    def refresh_modules(self: Any) -> None:
        if self.auto_complete_only or not hasattr(self, "module_listbox"):
            return
        self.module_listbox.delete(0, tk.END)
        self._modules_cache = []
        if self.selected_course_id is None:
            self.selected_module_id = None
            self.refresh_lessons()
            return
        self._modules_cache = self.db.list_modules(self.selected_course_id)
        for module in self._modules_cache:
            self.module_listbox.insert(tk.END, module["name"])
        if not self._modules_cache:
            self.selected_module_id = None
            self.refresh_lessons()

    def refresh_lessons(self: Any) -> None:
        if self.auto_complete_only or not hasattr(self, "lessons_tree"):
            return
        for item in self.lessons_tree.get_children():
            self.lessons_tree.delete(item)
        if self.selected_module_id is None:
            return
        for lesson in self.db.list_lessons(self.selected_module_id):
            self.lessons_tree.insert(
                "",
                tk.END,
                values=(
                    f"{lesson['lesson_number']:02d}",
                    lesson["title"],
                    lesson["resolution"],
                    format_duration(lesson.get("duration_seconds", 0.0)),
                    "Yes" if lesson["subtitle_path"] else "No",
                    "Yes" if lesson["transcript_path"] else "No",
                    format_size(lesson["file_size_bytes"]),
                    lesson["status"],
                ),
            )

    def _on_course_select(self: Any, _event: Any = None) -> None:
        sel = self.course_listbox.curselection()
        if not sel:
            return
        self.selected_course_id = self._courses_cache[sel[0]]["id"]
        self.selected_module_id = None
        self.refresh_modules()

    def _on_module_select(self: Any, _event: Any = None) -> None:
        sel = self.module_listbox.curselection()
        if not sel:
            return
        self.selected_module_id = self._modules_cache[sel[0]]["id"]
        self.refresh_lessons()

    def _add_course(self: Any) -> None:
        name = ctk.CTkInputDialog(text="Enter course name:", title="Add Course").get_input()
        if name and name.strip():
            try:
                self.db.add_course(name.strip())
                self.db.log_activity("INFO", f"Added course: {name.strip()}")
                self.refresh_courses()
                self.refresh_stats()
                self.refresh_logs()
            except Exception as exc:
                get_messagebox().showerror("Error", str(exc))

    def _edit_course(self: Any) -> None:
        if self.selected_course_id is None:
            get_messagebox().showinfo("Select Course", "Please select a course to edit.")
            return
        new_name = ctk.CTkInputDialog(text="Enter new course name:", title="Edit Course").get_input()
        if new_name and new_name.strip():
            try:
                self.db.update_course(self.selected_course_id, new_name.strip())
                self.db.log_activity("INFO", f"Renamed course to: {new_name.strip()}")
                self.refresh_courses()
                self.refresh_logs()
            except Exception as exc:
                get_messagebox().showerror("Error", str(exc))

    def _delete_course(self: Any) -> None:
        if self.selected_course_id is None:
            return
        if get_messagebox().askyesno("Confirm Delete", "Delete selected course and its records?"):
            self.db.delete_course(self.selected_course_id)
            self.db.log_activity("INFO", "Deleted a course.")
            self.selected_course_id = None
            self.selected_module_id = None
            self.refresh_courses()
            self.refresh_stats()
            self.refresh_logs()

    def _add_module(self: Any) -> None:
        if self.selected_course_id is None:
            get_messagebox().showinfo("Select Course", "Please select a course first.")
            return
        name = ctk.CTkInputDialog(text="Enter module name:", title="Add Module").get_input()
        if name and name.strip():
            try:
                self.db.add_module(self.selected_course_id, name.strip())
                self.db.log_activity("INFO", f"Added module: {name.strip()}")
                self.refresh_modules()
                self.refresh_stats()
                self.refresh_logs()
            except Exception as exc:
                get_messagebox().showerror("Error", str(exc))

    def _edit_module(self: Any) -> None:
        if self.selected_module_id is None:
            get_messagebox().showinfo("Select Module", "Please select a module to edit.")
            return
        new_name = ctk.CTkInputDialog(text="Enter new module name:", title="Edit Module").get_input()
        if new_name and new_name.strip():
            try:
                self.db.update_module(self.selected_module_id, new_name.strip())
                self.db.log_activity("INFO", f"Renamed module to: {new_name.strip()}")
                self.refresh_modules()
                self.refresh_logs()
            except Exception as exc:
                get_messagebox().showerror("Error", str(exc))

    def _delete_module(self: Any) -> None:
        if self.selected_module_id is None:
            return
        if get_messagebox().askyesno("Confirm Delete", "Delete selected module and its lesson records?"):
            self.db.delete_module(self.selected_module_id)
            self.db.log_activity("INFO", "Deleted a module.")
            self.selected_module_id = None
            self.refresh_modules()
            self.refresh_stats()
            self.refresh_logs()

    def _get_selected_course_and_module(self: Any) -> tuple[dict, dict] | None:
        if self.selected_course_id is None or self.selected_module_id is None:
            get_messagebox().showinfo("Select Target", "Please select both a Course and a Module first.")
            return None
        course = next((c for c in self._courses_cache if c["id"] == self.selected_course_id), None)
        module = next((m for m in self._modules_cache if m["id"] == self.selected_module_id), None)
        return (course, module) if course and module else None

    def _import_files(self: Any) -> None:
        target = self._get_selected_course_and_module()
        if not target:
            return
        paths = get_filedialog().askopenfilenames(
            title="Select Officially Downloaded Videos",
            filetypes=[("MP4 videos", "*.mp4")],
        )
        if paths:
            self._run_import(target[0], target[1], [Path(p) for p in paths])

    def _import_folder(self: Any) -> None:
        target = self._get_selected_course_and_module()
        if not target:
            return
        folder = get_filedialog().askdirectory(title="Select Folder Containing Downloaded Files")
        if folder:
            files = [p for p in Path(folder).iterdir() if p.is_file() and p.suffix.lower() == ".mp4"]
            self._run_import(target[0], target[1], files)

    def _run_import(self: Any, course: dict, module: dict, files: list[Path]) -> None:
        self.import_files_btn.configure(state="disabled")
        self.import_folder_btn.configure(state="disabled")
        dup_mode = self.db.get_setting("duplicate_handling", "skip")

        def worker() -> None:
            try:
                summary = import_files_to_module(
                    db=self.db,
                    library_root=self.library_root,
                    course_folder=course["folder_name"],
                    module_id=module["id"],
                    module_folder=module["folder_name"],
                    file_paths=files,
                    duplicate_handling=dup_mode,
                )
            except Exception as exc:
                self.db.log_activity("ERROR", f"Manual import failed: {exc}")
                _dispatch_ui(
                    self,
                    lambda err=str(exc): (
                        self.import_files_btn.configure(state="normal"),
                        self.import_folder_btn.configure(state="normal"),
                        get_messagebox().showerror("Import Failed", f"Could not import files:\n{err}"),
                    ),
                )
                return
            _dispatch_ui(self, lambda s=summary: self._on_import_complete(s))

        get_threading().Thread(target=worker, daemon=True).start()

    def _on_import_complete(self: Any, summary: Any) -> None:
        self.import_files_btn.configure(state="normal")
        self.import_folder_btn.configure(state="normal")
        self.refresh_lessons()
        self.refresh_stats()
        self.refresh_logs()
        get_messagebox().showinfo(
            "Import Complete",
            f"Imported: {summary.imported_count}\n"
            f"Upgraded: {summary.upgraded_count}\n"
            f"Duplicates skipped: {summary.duplicate_count}\n"
            f"Corrupted/Incomplete: {summary.corrupted_count}\n"
            f"Unrelated files skipped: {summary.skipped_count}",
        )

    def _toggle_watcher(self: Any) -> None:
        enabled = self.watcher_var.get()
        self.db.set_setting("auto_organize", "1" if enabled else "0")
        if enabled:
            self._start_watcher()
        else:
            self._stop_watcher()

    def _start_watcher(self: Any) -> None:
        if self.watcher and self.watcher.is_running:
            return
        self.watcher = DownloadsWatcher(
            watch_dir=self.download_dir,
            on_files_ready=lambda files: _dispatch_ui(self, lambda f=files: self._on_watched_files(f)),
        )
        self.watcher.start()
        self.db.log_activity("INFO", f"Started watching: {self.download_dir}")
        self.refresh_logs()

    def _stop_watcher(self: Any) -> None:
        if self.watcher:
            self.watcher.stop()
            self.watcher = None
            self.db.log_activity("INFO", "Stopped Downloads watcher.")
            self.refresh_logs()

    def _on_watched_files(self: Any, files: list[Path]) -> None:
        if self.agent.is_running:
            return
        if self.selected_course_id is None or self.selected_module_id is None:
            self.db.log_activity(
                "WARNING",
                f"Detected {len(files)} new file(s) in Downloads, but no Course/Module is selected.",
            )
            self.refresh_logs()
            return
        course = next((c for c in self._courses_cache if c["id"] == self.selected_course_id), None)
        module = next((m for m in self._modules_cache if m["id"] == self.selected_module_id), None)
        if not course or not module:
            return
        self._run_import(course, module, files)

    def _open_output_folder(self: Any) -> None:
        target = self.library_root
        if self.selected_course_id is not None:
            course = next((c for c in self._courses_cache if c["id"] == self.selected_course_id), None)
            if course and (self.library_root / course["folder_name"]).exists():
                target = self.library_root / course["folder_name"]
                if self.selected_module_id is not None:
                    module = next((m for m in self._modules_cache if m["id"] == self.selected_module_id), None)
                    if module and (target / module["folder_name"]).exists():
                        target = target / module["folder_name"]
        try:
            os.startfile(target)
        except OSError as exc:
            get_messagebox().showerror("Open Folder Failed", f"Could not open {target}:\n{exc}")
