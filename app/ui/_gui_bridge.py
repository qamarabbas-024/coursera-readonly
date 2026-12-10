"""Dynamic lookup bridge for `app.gui` module-level symbols so existing test patches stay active."""

from __future__ import annotations

import sys
import threading as _stdlib_threading
from tkinter import filedialog as _stdlib_filedialog
from tkinter import messagebox as _stdlib_messagebox
from typing import Any


def get_messagebox() -> Any:
    """Resolve `messagebox` dynamically from `app.gui` when loaded, else stdlib."""
    gui_mod = sys.modules.get("app.gui")
    return getattr(gui_mod, "messagebox", _stdlib_messagebox)


def get_filedialog() -> Any:
    """Resolve `filedialog` dynamically from `app.gui` when loaded, else stdlib."""
    gui_mod = sys.modules.get("app.gui")
    return getattr(gui_mod, "filedialog", _stdlib_filedialog)


def get_threading() -> Any:
    """Resolve `threading` dynamically from `app.gui` when loaded, else stdlib."""
    gui_mod = sys.modules.get("app.gui")
    return getattr(gui_mod, "threading", _stdlib_threading)
