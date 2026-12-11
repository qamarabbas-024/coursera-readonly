"""Entry point for Universal Coursera Study Manager."""

import argparse
import ctypes
import sys
import traceback
from pathlib import Path

from app.database import Database
from app.diagnostics import format_health_report, run_system_health_check
from app.gui import CourseraStudyManagerApp


def _show_native_error(title: str, message: str) -> None:
    """Show a visible Windows MessageBox even when launched silently via pythonw.exe."""
    if sys.platform == "win32":
        try:
            ctypes.windll.user32.MessageBoxW(0, str(message), str(title), 0x10)
            return
        except Exception:
            pass
    print(f"[{title}] {message}", file=sys.stderr)


def _acquire_single_instance_mutex(name: str = "Global\\CourseraStudyManager_SingleInstance") -> object | None:
    """Prevent duplicate GUI instances fighting over SQLite DB and Chrome debug port."""
    if sys.platform != "win32":
        return None
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.CreateMutexW(None, False, name)
        if not handle:
            return None
        # ERROR_ALREADY_EXISTS == 183
        if kernel32.GetLastError() == 183:
            kernel32.CloseHandle(handle)
            _show_native_error(
                "Coursera Auto-Complete Already Running",
                "An instance of Coursera Auto-Complete is already open.\n"
                "Check your taskbar or close the existing window first.",
            )
            raise SystemExit(0)
        return handle
    except SystemExit:
        raise
    except Exception:
        return None


def _enforce_hardware_lock_if_enabled(base_dir: Path) -> None:
    """Enforce hardware-tied license on locked client deployments (.locked_client marker)."""
    if not (base_dir / ".locked_client").exists():
        return
    kit_dir = base_dir / "license_kit"
    if kit_dir.exists() and str(kit_dir) not in sys.path:
        sys.path.insert(0, str(kit_dir))
    try:
        from license_guard import require_valid_license
    except Exception as exc:
        _show_native_error(
            "Coursera Auto-Complete — License Module Error",
            f"Security module missing or corrupted.\n\nDetails: {exc}",
        )
        raise SystemExit(1) from exc
    require_valid_license(base_dir / "license.lic")
    try:
        from auto_updater import check_and_apply_client_update
        check_and_apply_client_update(base_dir)
    except Exception:
        pass


def main() -> None:
    base_dir = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(
        description="Universal Coursera Study Manager",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  python main.py                              Launch the full desktop GUI\n"
            "  python main.py --auto-complete-only         Launch no-download auto-complete mode\n"
            "  python main.py --auto-scan-google-it-support  Auto-scan Google IT Support courses\n"
            "  python main.py --health-check               Run non-interactive diagnostics and exit\n"
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version="Universal Coursera Study Manager 2.0",
    )
    parser.add_argument(
        "--auto-scan-google-it-support",
        action="store_true",
        help="Automatically scan My Learning and download the configured Google IT Support courses.",
    )
    parser.add_argument(
        "--auto-complete-only",
        action="store_true",
        help="Launch the streamlined no-download auto-complete mode for all enrolled courses.",
    )
    parser.add_argument(
        "--manual",
        action="store_true",
        help="Launch without automatic resume or auto-scan.",
    )
    parser.add_argument(
        "--health-check",
        action="store_true",
        help="Run non-interactive system health & telemetry diagnostics and exit.",
    )
    args = parser.parse_args()

    if args.health_check:
        try:
            with Database(base_dir / "coursera_manager.db") as db:
                library_root = Path(db.get_setting("library_dir", str(base_dir / "Library")))
                health = run_system_health_check(base_dir, db, library_root)
                history = db.load_run_history()
                print(format_health_report(health, history))
            raise SystemExit(0 if health["overall_ok"] else 1)
        except SystemExit:
            raise
        except Exception as exc:
            print(f"[ERROR] Health check failed: {exc}")
            raise SystemExit(1) from exc

    _enforce_hardware_lock_if_enabled(base_dir)
    _mutex_handle = _acquire_single_instance_mutex()

    kwargs: dict[str, bool] = {
        "auto_scan_google_it_support": args.auto_scan_google_it_support,
    }
    if args.auto_complete_only:
        kwargs["auto_complete_only"] = True
    if args.manual:
        kwargs["manual"] = True

    try:
        app = CourseraStudyManagerApp(**kwargs)
        app.mainloop()
    except SystemExit:
        raise
    except Exception as exc:
        log_dir = base_dir / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        crash_file = log_dir / "startup_crash.log"
        crash_file.write_text(traceback.format_exc(), encoding="utf-8")
        _show_native_error(
            "Coursera Auto-Complete — Startup Error",
            f"The application encountered an unexpected error:\n\n{exc}\n\n"
            f"Crash details saved to:\n{crash_file}",
        )
        raise SystemExit(1) from exc
    finally:
        if _mutex_handle and sys.platform == "win32":
            try:
                ctypes.windll.kernel32.CloseHandle(_mutex_handle)
            except Exception:
                pass


if __name__ == "__main__":
    main()
