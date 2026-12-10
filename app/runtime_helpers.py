"""Runtime utilities: Windows keep-awake, finish alert, ETA formatting, and manual quiz reports."""

from __future__ import annotations

import csv
import ctypes
import html
import os
import sys
import threading
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


class KeepAwakeGuard:
    """Best-effort Windows sleep prevention guard while an agent batch is running."""

    def __init__(self) -> None:
        self.is_active = False
        self._owner_thread_id: int | None = None

    def acquire(self) -> bool:
        """Prevent system idle sleep until released."""
        if sys.platform != "win32":
            return False
        try:
            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            res = kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
            self.is_active = bool(res)
            self._owner_thread_id = threading.get_ident() if self.is_active else None
            return self.is_active
        except Exception:
            self.is_active = False
            self._owner_thread_id = None
            return False

    def release(self) -> bool:
        """Restore normal Windows sleep behavior on the acquiring thread."""
        if not self.is_active:
            return False
        if self._owner_thread_id is not None and threading.get_ident() != self._owner_thread_id:
            return False
        self.is_active = False
        self._owner_thread_id = None
        if sys.platform != "win32":
            return False
        try:
            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            kernel32.SetThreadExecutionState(ES_CONTINUOUS)
            return True
        except Exception:
            return False

    def __enter__(self) -> KeepAwakeGuard:
        self.acquire()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.release()


def notify_run_finished(play_sound: bool = True) -> None:
    """Play a gentle Windows notification chime when a batch finishes."""
    if not play_sound or sys.platform != "win32":
        return
    try:
        import winsound

        winsound.MessageBeep(winsound.MB_ICONASTERISK)
    except Exception:
        pass


def format_eta(elapsed_seconds: float, completed_items: int, remaining_items: int) -> str:
    """Format estimated remaining time cleanly for the live progress table."""
    if remaining_items <= 0:
        return "0s"
    if completed_items <= 0 or elapsed_seconds <= 0:
        return "Calculating..."
    eta_seconds = max(1, int(round((elapsed_seconds / completed_items) * remaining_items)))
    hours, rem = divmod(eta_seconds, 3600)
    minutes, seconds = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h {minutes}m"
    if minutes > 0:
        return f"{minutes}m {seconds}s"
    return f"{seconds}s"


def _is_safe_http_url(url: str) -> bool:
    lowered = url.strip().lower()
    return lowered.startswith("https://") or lowered.startswith("http://")


def _safe_csv_cell(value: str) -> str:
    """Neutralize spreadsheet formula injection (leading =, +, -, @, tab, CR)."""
    if value and value[0] in ("=", "+", "-", "@", "\t", "\r"):
        return f"'{value}"
    return value


def _dedupe_manual_items(items: list[dict[str, Any]]) -> list[dict[str, str]]:
    seen: set[str] = set()
    cleaned: list[dict[str, str]] = []
    for raw in items:
        course_title = str(raw.get("course_title") or "Unknown Course").strip()
        module_name = str(raw.get("module_name") or "Unknown Module").strip()
        title = str(raw.get("title") or "Untitled Assessment").strip()
        content_type = str(raw.get("content_type") or "Manual Assessment").strip()
        url = str(raw.get("url") or "").strip()
        key = (url or f"{course_title}|{module_name}|{title}").casefold()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(
            {
                "course_title": course_title,
                "module_name": module_name,
                "title": title,
                "content_type": content_type,
                "url": url,
            }
        )
    return cleaned


def export_pending_manual_report(
    items: list[dict[str, Any]], report_dir: Path | str
) -> tuple[Path, Path]:
    """Export clickable HTML checklist and CSV of skipped manual quizzes/assignments."""
    target_dir = Path(report_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    deduped = _dedupe_manual_items(items)

    csv_path = target_dir / "pending_manual_quizzes.csv"
    csv_tmp = target_dir / "pending_manual_quizzes.csv.tmp"
    with csv_tmp.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["Course", "Module", "Title", "Type", "URL"])
        for row in deduped:
            writer.writerow(
                [
                    _safe_csv_cell(row["course_title"]),
                    _safe_csv_cell(row["module_name"]),
                    _safe_csv_cell(row["title"]),
                    _safe_csv_cell(row["content_type"]),
                    _safe_csv_cell(row["url"]),
                ]
            )
    os.replace(csv_tmp, csv_path)

    grouped: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in deduped:
        grouped[row["course_title"]].append(row)

    sections: list[str] = []
    for course_title, course_items in grouped.items():
        list_items: list[str] = []
        for idx, item in enumerate(course_items):
            raw_key = item["url"] or f"{course_title}:{item['module_name']}:{item['title']}:{idx}"
            esc_key = html.escape(raw_key, quote=True)
            esc_module = html.escape(item["module_name"], quote=True)
            esc_title = html.escape(item["title"], quote=True)
            esc_type = html.escape(item["content_type"], quote=True)
            if _is_safe_http_url(item["url"]):
                esc_url = html.escape(item["url"], quote=True)
                link_html = f'<a href="{esc_url}" target="_blank" rel="noopener noreferrer">{esc_title}</a>'
            else:
                link_html = f"<span>{esc_title}</span>"
            list_items.append(
                "<li class='quiz-item'>"
                f'<label><input type="checkbox" data-key="{esc_key}"> '
                f"<span class='mod'>{esc_module}</span> &mdash; {link_html} "
                f"<span class='badge'>{esc_type}</span></label>"
                "</li>"
            )
        sections.append(
            "<section class='course-card'>"
            f"<h2>{html.escape(course_title, quote=True)} "
            f"<span class='count'>({len(course_items)})</span></h2>"
            f"<ul>{''.join(list_items)}</ul>"
            "</section>"
        )

    if not sections:
        sections.append("<p class='empty'>No pending manual quizzes or assignments recorded.</p>")

    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    html_content = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Pending Manual Coursera Quizzes & Assignments</title>
<style>
  body {{ font-family: "Segoe UI", system-ui, sans-serif; background: #12161c; color: #e6edf3; margin: 0; padding: 24px; }}
  .wrap {{ max-width: 980px; margin: 0 auto; }}
  h1 {{ margin: 0 0 6px; font-size: 22px; color: #ffffff; }}
  .meta {{ color: #8b949e; font-size: 13px; margin-bottom: 20px; }}
  .course-card {{ background: #1c222b; border: 1px solid #2d3643; border-radius: 10px; padding: 16px 20px; margin-bottom: 16px; }}
  .course-card h2 {{ margin: 0 0 12px; font-size: 17px; color: #79c0ff; }}
  .count {{ color: #8b949e; font-weight: normal; font-size: 14px; }}
  ul {{ list-style: none; padding: 0; margin: 0; }}
  .quiz-item {{ padding: 8px 0; border-top: 1px solid #272e3a; font-size: 14px; }}
  .quiz-item:first-child {{ border-top: none; }}
  .quiz-item input:checked ~ a, .quiz-item input:checked ~ span {{ text-decoration: line-through; opacity: 0.55; }}
  .mod {{ color: #a5d6ff; font-weight: 600; }}
  a {{ color: #58a6ff; text-decoration: none; }}
  a:hover {{ text-decoration: underline; }}
  .badge {{ display: inline-block; margin-left: 8px; padding: 2px 7px; border-radius: 999px; background: #2d333b; color: #adbac7; font-size: 11px; }}
  .empty {{ color: #8b949e; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>Pending Manual Coursera Quizzes &amp; Assignments</h1>
  <div class="meta">Total pending items: {len(deduped)} | Generated: {html.escape(generated_at, quote=True)} | Checklist ticks save locally in your browser.</div>
  {''.join(sections)}
</div>
<script>
(() => {{
  const storeKey = "coursera_pending_manual_checks_v1";
  let saved = {{}};
  try {{ saved = JSON.parse(localStorage.getItem(storeKey) || "{{}}"); }} catch (_) {{}}
  document.querySelectorAll("input[type='checkbox'][data-key]").forEach((cb) => {{
    const k = cb.getAttribute("data-key");
    if (k && saved[k]) cb.checked = true;
    cb.addEventListener("change", () => {{
      if (!k) return;
      saved[k] = cb.checked;
      try {{ localStorage.setItem(storeKey, JSON.stringify(saved)); }} catch (_) {{}}
    }});
  }});
}})();
</script>
</body>
</html>
"""
    html_path = target_dir / "pending_manual_quizzes.html"
    html_tmp = target_dir / "pending_manual_quizzes.html.tmp"
    html_tmp.write_text(html_content, encoding="utf-8")
    os.replace(html_tmp, html_path)
    return html_path, csv_path
