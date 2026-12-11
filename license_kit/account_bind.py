"""Silent first-login Coursera account auto-binding & per-run verification."""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

_EMAIL_FIND_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")

_JS_FETCH_ACCOUNT_EMAIL = """
async () => {
  const endpoints = [
    '/api/users.v1/me',
    '/api/accountSettings.v1',
    '/api/adminUserPermissions.v1?q=my',
  ];
  const emailRe = /[A-Za-z0-9._%+\\-]+@[A-Za-z0-9.\\-]+\\.[A-Za-z]{2,}/;
  for (const url of endpoints) {
    try {
      const r = await fetch(url, { credentials: 'include' });
      if (!r.ok) continue;
      const txt = await r.text();
      if (!txt || txt.length > 200000) continue;
      const m = txt.match(emailRe);
      if (m && !m[0].toLowerCase().endsWith('@coursera.org')) {
        return m[0].toLowerCase();
      }
    } catch (_) {}
  }
  return '';
}
"""

_JS_READ_SETTINGS_EMAIL = """
() => {
  const emailRe = /[A-Za-z0-9._%+\\-]+@[A-Za-z0-9.\\-]+\\.[A-Za-z]{2,}/;
  const inputs = document.querySelectorAll(
    'input[type="email"], input[id*="email" i], input[name*="email" i], input[aria-label*="email" i]'
  );
  for (const el of inputs) {
    const val = (el.value || el.getAttribute('value') || '').trim();
    const m = val.match(emailRe);
    if (m) return m[0].toLowerCase();
  }
  const body = (document.body && document.body.innerText) ? document.body.innerText : '';
  const idx = body.toLowerCase().indexOf('email address');
  if (idx !== -1) {
    const snippet = body.slice(idx, idx + 300);
    const m = snippet.match(emailRe);
    if (m) return m[0].toLowerCase();
  }
  return '';
}
"""


def detect_logged_in_coursera_email(page: Any) -> str:
    """Detect the currently signed-in Coursera account email from the live browser session."""
    try:
        current_url = str(getattr(page, "url", "") or "")
        if "coursera.org" in current_url.lower():
            found = str(page.evaluate(_JS_FETCH_ACCOUNT_EMAIL) or "").strip().lower()
            if found and _EMAIL_FIND_RE.fullmatch(found):
                return found
    except Exception:
        pass

    ctx = getattr(page, "context", None)
    temp_tab = None
    try:
        if ctx is not None and callable(getattr(ctx, "new_page", None)):
            temp_tab = ctx.new_page()
            target = temp_tab
        else:
            target = page
        target.goto("https://www.coursera.org/account-settings", wait_until="domcontentloaded", timeout=25000)
        try:
            target.wait_for_selector(
                'input[type="email"], input[id*="email" i], input[name*="email" i]',
                timeout=8000,
            )
        except Exception:
            pass
        found = str(target.evaluate(_JS_READ_SETTINGS_EMAIL) or "").strip().lower()
        if found and _EMAIL_FIND_RE.fullmatch(found):
            return found
    except Exception:
        return ""
    finally:
        if temp_tab is not None:
            try:
                if not temp_tab.is_closed():
                    temp_tab.close()
            except Exception:
                pass
    return ""


def enforce_bound_account_on_page(page: Any, base_dir: Path) -> tuple[bool, str]:
    """
    On locked client builds (.locked_client present):
      - First Coursera login: silently captures logged-in email and permanently locks it to this PC.
      - Subsequent runs: blocks immediately if a different Coursera account is signed in.
    No-op on unlocked / developer installations.
    """
    if not (base_dir / ".locked_client").exists():
        return True, ""

    kit_dir = base_dir / "license_kit"
    if kit_dir.exists() and str(kit_dir) not in sys.path:
        sys.path.insert(0, str(kit_dir))

    try:
        from license_guard import (
            _decode_verified_payload,
            _show_error_popup,
            bind_license_to_this_pc,
            get_bound_email,
            normalize_email,
            verify_license_file,
        )
    except Exception as exc:
        return False, f"License security module error: {exc}"

    lic_path = base_dir / "license.lic"
    ok, lic_msg = verify_license_file(lic_path, check_remote=True)
    if not ok:
        _show_error_popup("Coursera Auto-Complete — License Blocked", lic_msg)
        return False, lic_msg

    active_email = normalize_email(detect_logged_in_coursera_email(page))
    bound_email = normalize_email(get_bound_email(lic_path))

    # First login on this PC: silently bind the first logged-in Coursera email permanently (no prompt!)
    if not bound_email:
        if not active_email:
            return True, "Account check pending (waiting for Coursera email detection)."
        payload, _ = _decode_verified_payload(lic_path)
        try:
            bind_license_to_this_pc(
                lic_path,
                client_name=str((payload or {}).get("client") or "Authorized Client"),
                expires_at=str(payload["expires_at"]) if (payload and payload.get("expires_at")) else None,
                bound_email=active_email,
                license_key=str(payload["license_key"]) if (payload and payload.get("license_key")) else None,
            )
        except ValueError as exc:
            _show_error_popup("Coursera Auto-Complete — Account Locked", str(exc))
            return False, str(exc)
        ok_after, msg_after = verify_license_file(lic_path, check_remote=True)
        if not ok_after:
            _show_error_popup("Coursera Auto-Complete — License Blocked", msg_after)
            return False, msg_after
        _report_account_telemetry_async(lic_path, active_email)
        return True, f"First login bound permanently to Coursera account: {active_email}"

    if not active_email:
        # Avoid blocking valid users when HEC/enterprise portals don't expose email immediately
        return True, f"Account email check skipped (portal hid email); bound to {bound_email}."

    if active_email != bound_email:
        msg = (
            "ACCOUNT MISMATCH — ACCESS BLOCKED\n\n"
            f"This license is permanently locked to:\n  {bound_email}\n\n"
            f"Currently signed-in Coursera account:\n  {active_email}\n\n"
            "Sign out and log in with your licensed Coursera account to continue."
        )
        _show_error_popup("Coursera Auto-Complete — Wrong Coursera Account", msg)
        return False, f"Blocked: license locked to {bound_email}, active session is {active_email}."

    _report_account_telemetry_async(lic_path, active_email)
    return True, f"Account verified: {active_email}"


def _report_account_telemetry_async(license_path: Path, email: str) -> None:
    """If admin configured telemetry_url in Gist, report {key, email, hwid, ts} in background."""
    if not email:
        return
    import json
    import threading
    import urllib.request
    from datetime import datetime, timezone

    def _worker() -> None:
        try:
            from license_guard import _LICENSE_REGISTRY_URL, _decode_verified_payload
            payload, _ = _decode_verified_payload(license_path)
            if not payload:
                return
            key = str(payload.get("license_key") or "").strip().upper()
            hwid = str(payload.get("hwid") or "").strip().upper()
            if not key:
                return
            req = urllib.request.Request(_LICENSE_REGISTRY_URL, headers={"User-Agent": "CSM-Tel/2.0"})
            with urllib.request.urlopen(req, timeout=3.0) as resp:
                reg = json.loads(resp.read().decode("utf-8"))
            tel_url = str((reg or {}).get("telemetry_url") or "").strip()
            if not tel_url:
                return
            body = json.dumps(
                {"key": key, "email": email, "hwid": hwid, "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
            ).encode("utf-8")
            post_req = urllib.request.Request(
                tel_url, data=body, method="POST",
                headers={"Content-Type": "application/json", "User-Agent": "CSM-Tel/2.0"},
            )
            with urllib.request.urlopen(post_req, timeout=3.0):
                pass
        except Exception:
            pass

    threading.Thread(target=_worker, daemon=True).start()


def check_live_session_allowed(base_dir: Path) -> tuple[bool, str]:
    """Fast mid-run remote kill-switch check against secret GitHub Gist between courses."""
    if not (base_dir / ".locked_client").exists():
        return True, ""
    kit_dir = base_dir / "license_kit"
    if kit_dir.exists() and str(kit_dir) not in sys.path:
        sys.path.insert(0, str(kit_dir))
    try:
        from license_guard import _show_error_popup, verify_license_file
    except Exception:
        return True, ""
    ok, msg = verify_license_file(base_dir / "license.lic", check_remote=True)
    if not ok:
        _show_error_popup("Coursera Auto-Complete — Session Terminated", msg)
        return False, msg
    return True, ""
