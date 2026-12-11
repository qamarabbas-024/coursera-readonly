"""Silent auto-updater for locked Read-Only client installs (no admin/UAC required)."""

from __future__ import annotations

import json
import shutil
import tempfile
import urllib.request
import zipfile
from pathlib import Path

_REGISTRY_URL = (
    "https://gist.githubusercontent.com/qamarabbas-024/"
    "b065cf46fe17ef00d41f0e8246f53804/raw/csm_licenses.json"
)
_REPO_ZIP_URL = "https://github.com/qamarabbas-024/coursera-readonly/archive/refs/heads/main.zip"
_ADMIN_STRIP = {"keygen.py", "manage_licenses.py", "admin_dashboard.py"}


def check_and_apply_client_update(base_dir: Path, timeout: float = 4.0) -> bool:
    """
    Compare remote `app_version` in secret Gist with local `.app_version`.
    If newer, download & refresh only app/, license_kit/, and main.py (preserving DB, login, license, .venv).
    Returns True if an update was applied.
    """
    if not (base_dir / ".locked_client").exists():
        return False
    try:
        req = urllib.request.Request(
            _REGISTRY_URL,
            headers={"User-Agent": "CSM-Updater/2.0", "Cache-Control": "no-cache"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return False
            reg = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return False

    # Support per-client selective updates via keys[KEY].target_version / auto_update
    lic_key = ""
    try:
        import base64
        lic_file = base_dir / "license.lic"
        if lic_file.exists():
            env = json.loads(lic_file.read_text(encoding="utf-8"))
            pl = json.loads(base64.b64decode(str(env.get("payload") or "").encode("ascii")).decode("utf-8"))
            lic_key = str((pl or {}).get("license_key") or "").strip().upper()
    except Exception:
        lic_key = ""

    remote_ver = str((reg or {}).get("app_version") or "").strip()
    if lic_key:
        entry = ((reg or {}).get("keys") or {}).get(lic_key)
        if isinstance(entry, dict):
            if entry.get("auto_update") is False:
                return False
            per_client_ver = str(entry.get("target_version") or "").strip()
            if per_client_ver:
                remote_ver = per_client_ver
    if not remote_ver:
        return False

    ver_file = base_dir / ".app_version"
    local_ver = ver_file.read_text(encoding="utf-8").strip() if ver_file.exists() else ""
    if local_ver == remote_ver:
        return False

    # Download & extract latest readonly code cleanly in user-writable temp dir
    try:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            zip_path = td_path / "update.zip"
            req_zip = urllib.request.Request(_REPO_ZIP_URL, headers={"User-Agent": "CSM-Updater/2.0"})
            with urllib.request.urlopen(req_zip, timeout=25.0) as r, zip_path.open("wb") as out:
                shutil.copyfileobj(r, out)

            extract_dir = td_path / "ext"
            with zipfile.ZipFile(zip_path, "r") as zf:
                zf.extractall(extract_dir)

            subdirs = [p for p in extract_dir.iterdir() if p.is_dir()]
            src_root = subdirs[0] if len(subdirs) == 1 and (subdirs[0] / "main.py").exists() else extract_dir
            if not (src_root / "main.py").exists() or not (src_root / "app").is_dir():
                return False

            # Refresh app/
            dst_app = base_dir / "app"
            if dst_app.exists():
                shutil.rmtree(dst_app, ignore_errors=True)
            shutil.copytree(src_root / "app", dst_app, dirs_exist_ok=True)

            # Refresh license_kit/ (excluding admin scripts)
            src_kit = src_root / "license_kit"
            if src_kit.is_dir():
                dst_kit = base_dir / "license_kit"
                dst_kit.mkdir(parents=True, exist_ok=True)
                for f in src_kit.glob("*.py"):
                    if f.name not in _ADMIN_STRIP:
                        shutil.copy2(f, dst_kit / f.name)

            # Refresh main.py + start_autocomplete_only.bat
            for fname in ("main.py", "start_autocomplete_only.bat"):
                sf = src_root / fname
                if sf.exists():
                    shutil.copy2(sf, base_dir / fname)

            ver_file.write_text(remote_ver, encoding="utf-8")
            return True
    except Exception:
        return False
