"""System health checks and structured run telemetry for Coursera Study Manager."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from app.browser.session_manager import find_installed_chrome
from app.database import Database

MIN_HEALTHY_FREE_GB = 2.0


def run_system_health_check(
    base_dir: Path,
    db: Database,
    library_root: Path | None = None,
) -> dict[str, Any]:
    """Inspect SQLite integrity, FFmpeg/Chrome runtimes, disk space, wheels, and queues."""
    checks: dict[str, dict[str, Any]] = {}

    try:
        db_ok, db_msg = db.check_integrity()
        journal_mode = db.get_journal_mode()
        checks["sqlite"] = {
            "status": "ok" if db_ok else "error",
            "detail": f"integrity={db_msg}, journal_mode={journal_mode}",
            "journal_mode": journal_mode,
        }
    except Exception as exc:
        checks["sqlite"] = {
            "status": "error",
            "detail": f"SQLite check failed: {exc}",
        }

    ffmpeg_path = shutil.which("ffmpeg")
    ffprobe_path = shutil.which("ffprobe")
    if ffmpeg_path and ffprobe_path:
        checks["ffmpeg"] = {
            "status": "ok",
            "detail": f"ffmpeg + ffprobe available ({Path(ffmpeg_path).parent})",
        }
    else:
        missing = [
            name
            for name, found in (("ffmpeg", ffmpeg_path), ("ffprobe", ffprobe_path))
            if not found
        ]
        checks["ffmpeg"] = {
            "status": "warn",
            "detail": f"Missing on PATH: {', '.join(missing)}",
        }

    chrome_path = find_installed_chrome()
    if chrome_path:
        checks["chrome"] = {
            "status": "ok",
            "detail": str(chrome_path),
        }
    else:
        checks["chrome"] = {
            "status": "warn",
            "detail": "Google Chrome executable not detected in standard paths.",
        }

    missing_library_root = library_root is not None and not library_root.exists()
    disk_target = (
        library_root
        if library_root is not None and library_root.exists()
        else base_dir
    )
    try:
        usage = shutil.disk_usage(disk_target)
        free_gb = round(usage.free / (1024 ** 3), 2)
        total_gb = round(usage.total / (1024 ** 3), 2)
        if missing_library_root:
            checks["disk"] = {
                "status": "warn",
                "detail": (
                    f"Configured library_root missing/disconnected ({library_root}); "
                    f"base_dir has {free_gb:.2f} GB free of {total_gb:.2f} GB ({disk_target})"
                ),
                "free_gb": free_gb,
            }
        else:
            checks["disk"] = {
                "status": "ok" if free_gb >= MIN_HEALTHY_FREE_GB else "warn",
                "detail": f"{free_gb:.2f} GB free of {total_gb:.2f} GB ({disk_target})",
                "free_gb": free_gb,
            }
    except OSError as exc:
        checks["disk"] = {
            "status": "warn",
            "detail": f"Could not inspect disk space: {exc}",
        }

    wheels_dir = base_dir / "wheels"
    wheel_count = len(list(wheels_dir.glob("*.whl"))) if wheels_dir.is_dir() else 0
    checks["offline_wheels"] = {
        "status": "ok",
        "detail": (
            f"{wheel_count} cached wheel(s) in {wheels_dir}"
            if wheel_count
            else "No offline wheels folder present (online pip install mode)."
        ),
        "wheel_count": wheel_count,
    }

    try:
        failed_count = len(db.load_failed_items())
        manual_count = len(db.load_pending_manual_items())
        has_checkpoint = db.load_run_checkpoint() is not None
        checks["runtime_queue"] = {
            "status": "ok" if failed_count == 0 else "warn",
            "detail": (
                f"failed_retry={failed_count}, pending_manual={manual_count}, "
                f"active_checkpoint={'yes' if has_checkpoint else 'no'}"
            ),
            "failed_count": failed_count,
            "pending_manual_count": manual_count,
            "has_checkpoint": has_checkpoint,
        }
    except Exception as exc:
        checks["runtime_queue"] = {
            "status": "warn",
            "detail": f"Could not inspect runtime queues: {exc}",
        }

    overall_ok = all(item.get("status") != "error" for item in checks.values())
    return {
        "checked_at": datetime.now().isoformat(timespec="seconds"),
        "overall_ok": overall_ok,
        "checks": checks,
    }


def build_run_metrics(
    *,
    mode: str,
    started_at: str,
    finished_at: str,
    duration_seconds: float,
    courses_processed: int,
    courses_cached_skipped: int,
    videos_completed: int,
    readings_completed: int,
    items_failed: int,
    manual_quizzes_found: int,
    stopped_early: bool,
) -> dict[str, Any]:
    """Build one normalized, JSON-serializable telemetry summary for an agent run."""
    clean_duration = round(max(0.0, float(duration_seconds)), 2)
    videos_ok = max(0, int(videos_completed))
    readings_ok = max(0, int(readings_completed))
    failed = max(0, int(items_failed))
    completed_total = videos_ok + readings_ok
    attempted_total = completed_total + failed
    success_rate_pct = (
        round((completed_total / attempted_total) * 100.0, 1)
        if attempted_total > 0
        else 100.0
    )
    avg_seconds_per_item = (
        round(clean_duration / attempted_total, 2) if attempted_total > 0 else 0.0
    )
    return {
        "mode": mode,
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_seconds": clean_duration,
        "courses_processed": max(0, int(courses_processed)),
        "courses_cached_skipped": max(0, int(courses_cached_skipped)),
        "videos_completed": videos_ok,
        "readings_completed": readings_ok,
        "items_failed": failed,
        "manual_quizzes_found": max(0, int(manual_quizzes_found)),
        "success_rate_pct": success_rate_pct,
        "avg_seconds_per_item": avg_seconds_per_item,
        "stopped_early": bool(stopped_early),
    }


def export_run_metrics_json(history: list[dict[str, Any]], report_dir: Path) -> Path:
    """Write run history telemetry atomically to reports/run_metrics.json."""
    target_dir = Path(report_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    out_path = target_dir / "run_metrics.json"
    payload = json.dumps(history, indent=2, ensure_ascii=False)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target_dir,
            prefix="run_metrics_",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, out_path)
    except Exception:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise
    return out_path


def format_health_report(
    health: dict[str, Any], history: list[dict[str, Any]]
) -> str:
    """Format system health checks and historical run metrics for CLI or dialog display."""
    checks = health.get("checks", {})
    lines = [
        f"Checked At : {health.get('checked_at', '')}",
        f"Overall    : {'HEALTHY' if health.get('overall_ok') else 'DEGRADED'}",
        "",
        "System Checks:",
    ]
    labels = {
        "sqlite": "SQLite DB",
        "ffmpeg": "FFmpeg/FFprobe",
        "chrome": "Chrome Browser",
        "disk": "Disk Space",
        "offline_wheels": "Offline Wheels",
        "runtime_queue": "Runtime Queues",
    }
    for key, title in labels.items():
        info = checks.get(key)
        if not isinstance(info, dict):
            continue
        badge = str(info.get("status", "unknown")).upper()
        lines.append(f"  [{badge}] {title}: {info.get('detail', '')}")

    lines.append("")
    lines.append(f"Run Telemetry ({len(history)} recorded run(s)):")
    if not history:
        lines.append("  No completed agent runs recorded yet.")
    else:
        avg_success = round(
            sum(float(r.get("success_rate_pct", 0.0)) for r in history) / len(history),
            1,
        )
        avg_sec = round(
            sum(float(r.get("avg_seconds_per_item", 0.0)) for r in history) / len(history),
            2,
        )
        latest = history[-1]
        lines.append(f"  Average Success Rate : {avg_success:.1f}%")
        lines.append(f"  Average Pace         : {avg_sec:.2f} s/item")
        lines.append(
            "  Latest Run           : "
            f"{latest.get('finished_at', '')} | mode={latest.get('mode', '')} | "
            f"duration={latest.get('duration_seconds', 0)}s | "
            f"videos={latest.get('videos_completed', 0)}, "
            f"readings={latest.get('readings_completed', 0)}, "
            f"failed={latest.get('items_failed', 0)}"
        )

    return "\n".join(lines)
