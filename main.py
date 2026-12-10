"""Entry point for Universal Coursera Study Manager."""

import argparse
from pathlib import Path

from app.database import Database
from app.diagnostics import format_health_report, run_system_health_check
from app.gui import CourseraStudyManagerApp


def main() -> None:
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
        base_dir = Path(__file__).resolve().parent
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

    kwargs: dict[str, bool] = {
        "auto_scan_google_it_support": args.auto_scan_google_it_support,
    }
    if args.auto_complete_only:
        kwargs["auto_complete_only"] = True
    if args.manual:
        kwargs["manual"] = True

    app = CourseraStudyManagerApp(**kwargs)
    app.mainloop()


if __name__ == "__main__":
    main()
