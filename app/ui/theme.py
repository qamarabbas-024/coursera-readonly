"""Shared UI formatting, styling, and lightweight Tkinter tooltip helpers."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk


def format_size(num_bytes: int) -> str:
    """Format byte count into human-readable MB or GB."""
    if num_bytes >= 1024**3:
        return f"{num_bytes / (1024**3):.2f} GB"
    return f"{num_bytes / (1024**2):.1f} MB"


def format_duration(seconds: float) -> str:
    """Format seconds into MM:SS."""
    total = int(seconds or 0)
    mins, secs = divmod(total, 60)
    return f"{mins:02d}:{secs:02d}"


def configure_treeview_style() -> None:
    """Apply dark-theme styling to ttk.Treeview widgets."""
    style = ttk.Style()
    style.theme_use("default")
    style.configure(
        "Treeview",
        background="#1e1e1e",
        foreground="#ffffff",
        fieldbackground="#1e1e1e",
        rowheight=26,
        borderwidth=0,
    )
    style.configure(
        "Treeview.Heading",
        background="#2b2b2b",
        foreground="#ffffff",
        relief="flat",
    )
    style.map("Treeview", background=[("selected", "#1f6aa5")])


class ToolTip:
    """Lightweight zero-dependency hover tooltip for Tkinter/CustomTkinter widgets."""

    def __init__(self, widget: tk.Misc, text: str, delay_ms: int = 450) -> None:
        self.widget = widget
        self.text = text
        self.delay_ms = delay_ms
        self._after_id: str | None = None
        self._tip_window: tk.Toplevel | None = None

        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")
        widget.bind("<Destroy>", self._hide, add="+")
        widget.bind("<FocusOut>", self._hide, add="+")
        widget.bind("<Unmap>", self._hide, add="+")

    def _schedule(self, _event: tk.Event | None = None) -> None:
        self._cancel_scheduled()
        try:
            if self.widget.winfo_exists():
                self._after_id = self.widget.after(self.delay_ms, self._show)
        except (tk.TclError, RuntimeError):
            self._after_id = None

    def _cancel_scheduled(self) -> None:
        if self._after_id is not None:
            try:
                self.widget.after_cancel(self._after_id)
            except (tk.TclError, RuntimeError):
                pass
            self._after_id = None

    def _show(self) -> None:
        self._after_id = None
        if self._tip_window is not None:
            return
        try:
            if not self.widget.winfo_exists():
                return
            x = self.widget.winfo_rootx() + 14
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
            tip = tk.Toplevel(self.widget)
            tip.wm_overrideredirect(True)
            tip.wm_geometry(f"+{x}+{y}")
            label = tk.Label(
                tip,
                text=self.text,
                justify="left",
                background="#23272e",
                foreground="#f1f5f9",
                relief="solid",
                borderwidth=1,
                padx=8,
                pady=4,
                wraplength=320,
                font=("Segoe UI", 9),
            )
            label.pack()
            self._tip_window = tip
        except (tk.TclError, RuntimeError):
            self._hide()

    def _hide(self, _event: tk.Event | None = None) -> None:
        self._cancel_scheduled()
        if self._tip_window is not None:
            try:
                self._tip_window.destroy()
            except (tk.TclError, RuntimeError):
                pass
            self._tip_window = None
