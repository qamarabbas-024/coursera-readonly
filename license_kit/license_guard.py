"""Client-side hardware + silent first-login Coursera account + GitHub Gist license guard."""

from __future__ import annotations

import base64
import ctypes
import hashlib
import hmac
import json
import re
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from hwid import collect_hardware_signals, get_hardware_id, hash_signals

# Embedded signing secret & secret GitHub Gist registry (no env override so client cannot bypass)
_EMBEDDED_SECRET = "CSM-RO-9f3a7c1d8b4e2065a1c9e7d3b5f80246-QAMAR-2026"
_APP_SALT = "QAMAR-CSM-RO-V2"
_REG_ANCHOR_PATH = r"Software\CSMClientLock"
_LICENSE_REGISTRY_URL = (
    "https://gist.githubusercontent.com/qamarabbas-024/"
    "b065cf46fe17ef00d41f0e8246f53804/raw/csm_licenses.json"
)
_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")


def _show_error_popup(title: str, message: str) -> None:
    """Display a visible native Windows dialog even when launched via pythonw.exe."""
    if sys.platform == "win32":
        try:
            ctypes.windll.user32.MessageBoxW(0, str(message), str(title), 0x10)
            return
        except Exception:
            pass
    print(f"[{title}] {message}", file=sys.stderr)


def _sign_bytes(payload_bytes: bytes, secret: str = _EMBEDDED_SECRET) -> str:
    return hmac.new(secret.encode("utf-8"), payload_bytes, hashlib.sha256).hexdigest()


def normalize_email(email: str) -> str:
    return str(email or "").strip().lower()


def is_valid_email(email: str) -> bool:
    return bool(_EMAIL_RE.match(normalize_email(email)))


def _anchor_sig(hwid: str, bound_email: str) -> str:
    raw = f"{_APP_SALT}|ANCHOR|{hwid.upper()}|{normalize_email(bound_email)}".encode("utf-8")
    return _sign_bytes(raw)[:32]


def _write_registry_email_anchor(hwid: str, bound_email: str) -> None:
    """Persist signed PC->Account anchor in HKCU so deleting license.lic cannot reset the account."""
    if sys.platform != "win32" or not bound_email:
        return
    try:
        import winreg

        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _REG_ANCHOR_PATH) as key:
            winreg.SetValueEx(key, "BoundEmail", 0, winreg.REG_SZ, normalize_email(bound_email))
            winreg.SetValueEx(key, "AnchorSig", 0, winreg.REG_SZ, _anchor_sig(hwid, bound_email))
    except Exception:
        pass


def _read_registry_email_anchor(hwid: str) -> str:
    """Return previously bound account email for this PC if present & validly signed in HKCU."""
    if sys.platform != "win32":
        return ""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _REG_ANCHOR_PATH, 0, winreg.KEY_READ) as key:
            email, _ = winreg.QueryValueEx(key, "BoundEmail")
            sig, _ = winreg.QueryValueEx(key, "AnchorSig")
            email_norm = normalize_email(str(email))
            if email_norm and hmac.compare_digest(str(sig), _anchor_sig(hwid, email_norm)):
                return email_norm
    except Exception:
        return ""
    return ""


def _check_remote_registry(
    license_key: str,
    current_hwid: str,
    bound_email: str,
    timeout: float = 4.0,
) -> tuple[bool, str]:
    """Check secret GitHub Gist for remote revocation, key status, or expiry."""
    try:
        req = urllib.request.Request(
            _LICENSE_REGISTRY_URL,
            headers={"User-Agent": "CSM-LicenseCheck/2.0", "Cache-Control": "no-cache"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return True, ""
            reg = json.loads(resp.read().decode("utf-8"))
    except Exception:
        # Offline / temporary network blip: do not lock out a valid local signed license
        return True, ""

    if not isinstance(reg, dict):
        return True, ""

    revoked_hwids = {str(x).strip().upper() for x in (reg.get("revoked_hwids") or [])}
    if current_hwid.upper() in revoked_hwids:
        return False, "This computer's license has been revoked by the administrator."

    revoked_emails = {normalize_email(str(x)) for x in (reg.get("revoked_emails") or [])}
    if bound_email and normalize_email(bound_email) in revoked_emails:
        return False, f"License for account {bound_email} has been revoked."

    if license_key:
        keys = reg.get("keys") or {}
        entry = keys.get(license_key.strip().upper()) or keys.get(license_key.strip())
        if isinstance(entry, dict):
            if not entry.get("active", True):
                return False, f"License key '{license_key}' has been deactivated."
            pinned_hwid = str(entry.get("hwid") or "").strip().upper()
            if pinned_hwid and pinned_hwid != current_hwid.upper():
                return False, f"License key '{license_key}' is bound to another device."
            pinned_email = normalize_email(str(entry.get("pinned_email") or ""))
            if pinned_email and bound_email and normalize_email(bound_email) != pinned_email:
                return False, f"License key '{license_key}' is locked to Coursera account {pinned_email}."
            exp = entry.get("expires_at")
            if exp:
                try:
                    exp_dt = datetime.strptime(str(exp), "%Y-%m-%dT%H:%M:%SZ").replace(
                        tzinfo=timezone.utc
                    )
                    if datetime.now(timezone.utc) > exp_dt:
                        return False, f"License key '{license_key}' expired on {exp}."
                except Exception:
                    pass
    return True, ""


def bind_license_to_this_pc(
    license_path: str | Path,
    client_name: str = "Authorized Client",
    expires_at: str | None = None,
    bound_email: str | None = None,
    license_key: str | None = None,
) -> Path:
    """Bind license.lic permanently to THIS PC's hardware signals, key, and Coursera account."""
    signals = collect_hardware_signals()
    hashed = hash_signals(signals, _APP_SALT)
    hwid = get_hardware_id(_APP_SALT)

    anchored_email = _read_registry_email_anchor(hwid)
    requested_email = normalize_email(bound_email or "")
    if anchored_email:
        if requested_email and requested_email != anchored_email:
            raise ValueError(
                f"This PC is permanently locked to {anchored_email} and cannot be rebound to {requested_email}."
            )
        final_email = anchored_email
    else:
        final_email = requested_email

    # Preserve existing license_key if updating license.lic with newly captured email
    existing_payload, _ = _decode_verified_payload(license_path)
    final_key = (
        str(license_key or (existing_payload or {}).get("license_key") or "").strip().upper()
        or None
    )

    payload: dict[str, object] = {
        "v": 4,
        "hwid": hwid,
        "signals": hashed,
        "client": client_name.strip() or "Authorized Client",
        "license_key": final_key,
        "bound_email": final_email or None,
        "issued_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "expires_at": expires_at,
    }
    payload_bytes = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    envelope = {
        "payload": base64.b64encode(payload_bytes).decode("ascii"),
        "sig": _sign_bytes(payload_bytes),
    }
    out = Path(license_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(envelope, indent=2), encoding="utf-8")
    if final_email:
        _write_registry_email_anchor(hwid, final_email)
    return out


def _decode_verified_payload(license_path: str | Path) -> tuple[dict[str, object] | None, str]:
    path = Path(license_path)
    current_hwid = get_hardware_id(_APP_SALT)
    if not path.exists():
        return (
            None,
            f"License file not found.\n\nSend this Device ID to support:\n{current_hwid}",
        )
    try:
        envelope = json.loads(path.read_text(encoding="utf-8"))
        payload_bytes = base64.b64decode(str(envelope["payload"]).encode("ascii"))
        given_sig = str(envelope["sig"])
    except Exception:
        return None, "License file is corrupted or unreadable."

    expected_sig = _sign_bytes(payload_bytes)
    if not hmac.compare_digest(given_sig, expected_sig):
        return None, "License signature verification failed (file modified or invalid)."

    try:
        payload = json.loads(payload_bytes.decode("utf-8"))
    except Exception:
        return None, "License payload could not be decoded."
    if not isinstance(payload, dict):
        return None, "Invalid license payload structure."
    return payload, ""


def verify_license_file(
    license_path: str | Path,
    *,
    check_remote: bool = True,
) -> tuple[bool, str]:
    """Verify signature, fuzzy M-of-N hardware lock, anti-reset email anchor, expiry, and remote Gist."""
    payload, err = _decode_verified_payload(license_path)
    if payload is None:
        return False, err

    current_hwid = get_hardware_id(_APP_SALT)

    expires_at = payload.get("expires_at")
    if expires_at:
        try:
            exp_dt = datetime.strptime(str(expires_at), "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=timezone.utc
            )
            if datetime.now(timezone.utc) > exp_dt:
                return False, f"This license expired on {expires_at}."
        except Exception:
            return False, "Invalid expiry timestamp in license."

    stored_signals = payload.get("signals") or {}
    current_signals = hash_signals(collect_hardware_signals(), _APP_SALT)
    if isinstance(stored_signals, dict) and stored_signals:
        matches = sum(
            1
            for k, v in stored_signals.items()
            if k in current_signals and hmac.compare_digest(str(v), str(current_signals[k]))
        )
        required = 2 if len(stored_signals) >= 2 else 1
        if matches < required:
            return (
                False,
                f"This application is hardware-locked to another computer.\n\n"
                f"Current Device ID: {current_hwid}",
            )
    else:
        bound_hwid = str(payload.get("hwid", "")).strip().upper()
        if not bound_hwid or not hmac.compare_digest(current_hwid, bound_hwid):
            return (
                False,
                f"This application is hardware-locked to another computer.\n\n"
                f"Current Device ID: {current_hwid}",
            )

    lic_email = normalize_email(str(payload.get("bound_email") or ""))
    anchored_email = _read_registry_email_anchor(current_hwid)
    if anchored_email and lic_email and lic_email != anchored_email:
        return (
            False,
            f"License account mismatch.\nThis PC is permanently locked to: {anchored_email}",
        )

    effective_email = lic_email or anchored_email
    lic_key = str(payload.get("license_key") or "").strip().upper()
    if check_remote:
        rem_ok, rem_msg = _check_remote_registry(lic_key, current_hwid, effective_email)
        if not rem_ok:
            return False, rem_msg

    client = str(payload.get("client") or "Authorized Client")
    acct_info = f" | Account: {effective_email}" if effective_email else ""
    return True, f"Licensed to {client} ({current_hwid}{acct_info})"


def get_bound_email(license_path: str | Path) -> str:
    """Return the bound Coursera account email for this license/PC, or '' if not yet bound."""
    payload, _ = _decode_verified_payload(license_path)
    lic_email = normalize_email(str((payload or {}).get("bound_email") or ""))
    if lic_email:
        return lic_email
    return _read_registry_email_anchor(get_hardware_id(_APP_SALT))


def require_valid_license(license_path: str | Path) -> str:
    """Verify hardware + remote Gist license at startup (no manual email prompt; auto-captured on first Coursera login)."""
    ok, msg = verify_license_file(license_path, check_remote=True)
    if not ok:
        _show_error_popup("Coursera Auto-Complete — License Blocked", msg)
        sys.exit(1)
    return msg


if __name__ == "__main__":
    lic = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("license.lic")
    print(require_valid_license(lic))
