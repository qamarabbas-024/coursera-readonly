# Coursera Study Manager

A Windows desktop application for organizing course videos downloaded through Coursera's visible official controls and automating ungraded lesson completion (videos, readings, Coursera Coach dialogues, and ungraded app items) in a visible Chrome/Chromium session.

> **Safety & Academic Integrity Boundaries:**
> - Never bypasses login, DRM, CAPTCHAs, or access controls.
> - Never confirms paid checkouts, credit card prompts, or paid free trials during free/sponsored auto-enrollment.
> - Never auto-solves or submits graded quizzes, practice quizzes, exams, graded assignments, peer reviews, labs, or discussion prompts.

---

## Requirements

- Windows 10 or later.
- Python 3.10 or later (auto-installed via `winget` if missing).
- Google Chrome installed for visible Coursera sign-in/debugging (`chrome.exe`).
- Internet access and an enrolled Coursera account for course discovery and downloads (no Chrome extension required).

Keep the repository files together (`main.py`, `.bat` launchers, `app/`, `requirements.txt`); do not copy only `main.py`.

---

## Setup & Launch

Double-click [`setup.bat`](setup.bat) once on a new PC. Its 6-step self-healing setup scans for a real Python 3.10+ install (ignoring Windows Store stubs, installing Python 3.12 via `winget` if missing), builds/repairs `.venv` and `pip`, installs packages from a local `wheels\` folder first when present (for USB offline bundles, falling back online only for missing ABI wheels), verifies Playwright's Chromium runtime, installs/locates FFmpeg + FFprobe via `winget`, and registers User `PATH` entries.

### One-Line PowerShell Install (Windows)

Run a single command in Windows PowerShell to install or update into `%USERPROFILE%\CourseraStudyManager`, run `setup.bat --no-pause`, and create Desktop shortcuts (preserving existing `Library\`, `.venv\`, and `.db` files on updates):

```powershell
irm https://raw.githubusercontent.com/qamarabbas-024/coursera-study-manager/main/install.ps1 | iex
```

Optional overrides before piping:
- Custom folder: `$env:CSM_INSTALL_DIR = "D:\Coursera"`
- Private GitHub repo access: set a read-only `$env:CSM_GITHUB_TOKEN` in memory before running (never saved to disk).

### Launch Options

- **`start_autocomplete_only.bat`** (`main.py --auto-complete-only`): Streamlined 2-tab **Auto-Complete Engine (No Downloads)** — scans My Learning, auto-enrolls free/sponsored specialization sub-courses, completes videos, readings, Coach dialogues, and ungraded LTI apps with zero video downloads or download tabs.
- **`start.bat`** (`main.py`): Universal full 6-tab mode (`Library & Organizer`, `Verification Report`, `Coursera Agent`, `Download Manager`, `Activity Logs`, `Settings`); includes **Scan + Process All Courses**, selective course runs, official downloads + integrity verification, and auto-setup check if `.venv` is missing.
- **`start_manual.bat`**: Opens the same universal full GUI (`start.bat --manual`).

### Manual PowerShell Setup

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe main.py
```

---

## Agent Features, Productivity & Recovery

- **Free Specialization Sub-Course Auto-Enroll:** With **Auto-Enroll Cert Courses (Free)** enabled, enrolling in only **Course 1** of a 6–12+ course Specialization/Certificate lets the agent discover the parent specialization link right from Course 1 (or My Learning), expand `"Show more"` / `"Show all"`, scope strictly to `#courses`, and automatically enroll and complete remaining free/organization-sponsored sibling courses while skipping paid/trial prompts (`Escape`).
- **Live Course Progress & ETA:** Live per-course table in the `Coursera Agent` tab displaying `Course`, `Status`, `Videos`, `Readings`, `Manual Left`, and real-time `ETA`.
- **Crash-Safe Resume & Final Verification Pass:** Saves full course queue, completed courses, and per-lesson checkpoints to WAL SQLite after every completed item. After a laptop shutdown, power loss, or accidental close, **Resume Interrupted** (or automatic resume on startup in `start_autocomplete_only.bat`) picks up from the exact stopped lesson without re-scanning completed items; with **Final Verify After Finish** enabled, runs one live end-of-batch verification sweep across all courses once everything finishes (still skipping graded quizzes/assignments).
- **Retry Failed Only:** Retries only persisted failed completion items from previous runs without rescanning completed courses or touching graded quizzes.
- **Pending Quizzes Report:** Collects every skipped manual quiz/assignment/discussion prompt with direct clickable URLs into `reports\pending_manual_quizzes.html` (with browser-saved checkboxes) and `reports\pending_manual_quizzes.csv`, accessible anytime from the **Pending Quizzes Report** button.
- **Reset Cache & Clean Account Switch:** **Reset Cache** clears cached 100%-completed courses and 24-hour specialization caches without logging out. **Logout / Switch Account** clears cookies/session storage plus the previous account's failed queue, pending quiz list, checkpoint, and live table rows.
- **Keep PC Awake & Alert on Finish:** Prevents Windows idle sleep during active batches (always restored cleanly on stop/finish/close) and plays a notification chime on batch completion.
- **System Health & Run Telemetry:** Click **System Health** in the `Coursera Agent` tab (or run `.\.venv\Scripts\python.exe main.py --health-check`) to check SQLite WAL integrity, FFmpeg/FFprobe, Chrome, disk space, offline wheels, and aggregate per-run telemetry saved in SQLite and `reports\run_metrics.json`.
- **150% DPI Display Sizing & Silent Startup Attach:** Default `1160x660` (`minsize 960x580`) brings the GUI to the front without overflowing 150%-scaled screens, and attaches silently to an already-open debug Chrome (`localhost:9222`) without blocking startup popups.

---

## Speed & Reliability Pipeline

- **Single-JS DOM & SVG Inspection (`course_discovery.py`):** Collects module links and live SVG green-checkmark / `aria-label` completion states in one `page.evaluate` call per module, and uses `ITEM_LINK_SELECTOR` on reading/dialogue-only modules instead of waiting 22s for `/lecture/` links.
- **Same-Course SPA Lesson Navigation (`coursera_agent.py`):** Clicks visible sidebar outline links inside the active course instead of full `page.goto` reloads, protected by a stale `<video>` / heading swap guard so React finishes transitioning before completion checks begin.
- **Fast Video, Reading & Modal Handling (`coursera_agent.py`):** Sets `playbackRate = 2.0`, polls at `150ms` with in-JS `Skip`/`Continue` overlay dismissal, clicks already-visible `Mark as complete` buttons immediately, skips redundant second full-course rescans when pass 1 has zero failures, auto-dismisses non-payment `cds-Modal-container` overlays (`Close`, `Not now`, `Skip`, `Escape`), uses targeted `a[download]` / `download_video` selectors before generic button scans, and still green-checks videos if official downloads fail.
- **Safe Third-Party Tracker Blocking & Spec Cache (`session_manager.py`, `database.py`):** Aborts third-party analytics/ad beacons (`google-analytics`, `googletagmanager`, `hotjar`, `segment`, etc.) without touching Coursera pages, CDNs, auth, or video streams, and caches specialization course lists for 24 hours.

---

## Project Architecture

| Module | Role |
| :--- | :--- |
| `main.py` | CLI entry point (`--auto-complete-only`, `--auto-scan-google-it-support`, `--health-check`, `--version`, default universal mode) |
| `install.ps1` | Single-command Windows PowerShell installer/updater with Git + ZIP fallback and Desktop shortcuts |
| `app/gui.py` & `app/ui/` | Modular CustomTkinter desktop UI (`agent_tab.py`, `library_tab.py`, `secondary_tabs.py`, `theme.py`), live ETA table, course filter, tooltips, dynamic queue badges, **System Health** |
| `app/browser/coursera_agent.py` | Orchestrator composing `agent_state.py` (WAL checkpoints, telemetry, circuit breaker), `lesson_completion.py` (SPA navigation, video/reading/coach/app completion, final verify), `official_downloads.py` (4-item queue), and `library_audit.py` (disconnected-drive-safe audit) |
| `app/browser/selectors.py` | Centralized Coursera CSS/ARIA selectors shared across discovery, completion, downloads, and session management |
| `app/browser/course_discovery.py` | My Learning scan, fast DOM checkmark extraction, `"Show more"` specialization discovery, free auto-enroll with payment guards |
| `app/browser/lesson_classifier.py` | URL-type-first classification separating completable ungraded items from graded/manual items |
| `app/browser/session_manager.py` | Single-thread Playwright executor, CDP `9222` & persistent Chrome profile, permanent tab mute, tracker/font/image blocker, logout |
| `app/diagnostics.py` | SQLite/FFmpeg/Chrome/disk/wheels health checks, structured per-run telemetry builder, `reports/run_metrics.json` exporter |
| `app/runtime_helpers.py` | `KeepAwakeGuard`, finish chime, `format_eta`, CSV-injection-safe HTML/CSV `pending_manual_quizzes` checklist exporter |
| `app/database.py` | Thread-safe WAL SQLite storage (`courses`, `modules`, `lessons`, `external_video_registry`, `download_queue`, runtime JSON & telemetry history, backup/restore integrity checks) |
| `app/organizer.py` | Path-containment-safe organizer moving verified downloads to `Library\<Specialization>\<Course>\<Module>\01 - <Title>.mp4` + `.vtt`/`.txt` + JSON indexes |
| `app/ffprobe_checker.py` | FFprobe + full-decode FFmpeg integrity verification (`Verified` vs corrupt/missing audio) |
| `app/downloader.py` | Resumable `http`/`https` `Range` downloader (`DownloadManager`) with redacted errors |
| `app/watcher.py` | Background `Downloads` stabilization watcher with stale-path pruning (suppressed while agent is running) |
| `app/connectivity.py` | Hysteresis-guarded connectivity monitor that auto-pauses and auto-resumes network tasks on Wi-Fi drops |
| `app/security.py` | Filename sanitization, token/cookie/signed-URL query redaction in logs, and safe path containment guards |
| `pyproject.toml` & `.github/workflows/ci.yml` | Ruff lint configuration (`E, F, W, B, I`) and GitHub Actions Windows CI pipeline (ruff, compileall, `install.ps1` AST check, unit tests, `--health-check`) |

---

## Downloads, Library Organization & Restart Behavior

- Official downloads are staged into `staging_downloads\<Title>_<urlhash12>.mp4` (with automatic `~/Downloads` CDP fallback), full-decoded via FFprobe, and moved sequentially to `Library\<Course>\<Module>\01 - <Sanitized Title>.mp4` alongside `.vtt`, `.txt`, `course_info.json`, and `lesson_info.json`.
- Before downloading, existing records and library roots (`Library\`, `D:\Google IT Support`, `D:\`) are checked and FFprobe-verified to adopt already downloaded videos without re-downloading.
- Interrupted browser downloads are **not byte-resumable** across app restarts and retry cleanly from the start on the next run; partial staging files are never imported as complete videos.
- When closing during an active batch, wait until the agent reports idle before closing so the browser session and SQLite database close cleanly.

---

## Security & Tests

- Signed URL query strings (`Signature=`, `Key-Pair-Id=`, `Policy=`, `X-Amz-Signature=`, `X-Amz-Security-Token=`, `access_token=`), headers, and passwords are redacted before hitting logs or SQLite; library paths enforce containment inside `Library\`; direct downloads only accept `http`/`https`.
- `.gitignore` excludes virtual environments (`.venv/`), browser profiles (`browser_profile/`, `chrome_debug_profile/`), local DBs/backups/logs (`*.db*`, `logs/`), downloaded media (`Library/`, `staging_downloads/`), generated checklists/telemetry (`reports/`), USB exports (`start readonly/`), and offline wheels (`wheels/`).

Run the test suite and diagnostics:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe main.py --health-check
```
