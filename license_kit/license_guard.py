"""Client-side hardware license guard (fuzzy M-of-N matching, zero env bypass, native Win32 popup)."""

from __future__ import annotations

import base64
import ctypes
import hashlib
import hmac
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from hwid import collect_hardware_signals, get_hardware_id, hash_signals

# Compiled/embedded secret (NO os.environ override so client cannot bypass via env var)
_EMBEDDED_SECRET = "CSM-RO-9f3a7c1d8b4e2065a1c9e7d3b5f80246-QAMAR-2026"
_APP_SALT = "QAMAR-CSM-RO-V2"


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


def bind_license_to_this_pc(
    license_path: str | Path,
    client_name: str = "Authorized Client",
    expires_at: str | None = None,
) -> Path:
    """Bind a fresh license.lic permanently to THIS machine's hardware signals."""
    signals = collect_hardware_signals()
    hashed = hash_signals(signals, _APP_SALT)
    hwid = get_hardware_id(_APP_SALT)
    payload = {
        "v": 2,
        "hwid": hwid,
        "signals": hashed,
        "client": client_name.strip() or "Authorized Client",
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
    return out


def verify_license_file(license_path: str | Path) -> tuple[bool, str]:
    """Verify cryptographic signature, fuzzy M-of-N hardware binding, and optional expiry."""
    path = Path(license_path)
    current_hwid = get_hardware_id(_APP_SALT)
    if not path.exists():
        return (
            False,
            f"License file not found.\n\nSend this Device ID to support:\n{current_hwid}",
        )

    try:
        envelope = json.loads(path.read_text(encoding="utf-8"))
        payload_bytes = base64.b64decode(str(envelope["payload"]).encode("ascii"))
        given_sig = str(envelope["sig"])
    except Exception:
        return False, "License file is corrupted or unreadable."

    expected_sig = _sign_bytes(payload_bytes)
    if not hmac.compare_digest(given_sig, expected_sig):
        return False, "License signature verification failed (file modified or invalid)."

    try:
        payload = json.loads(payload_bytes.decode("utf-8"))
    except Exception:
        return False, "License payload could not be decoded."

    # Expiry check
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

    # M-of-N hardware signal match (require >=2 strong signals, or all if PC only has 1)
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

    client = str(payload.get("client") or "Authorized Client")
    return True, f"Licensed to {client} ({current_hwid})"


def require_valid_license(license_path: str | Path) -> str:
    """Verify hardware lock and show a native Windows popup + exit(1) if unauthorized."""
    ok, msg = verify_license_file(license_path)
    if not ok:
        _show_error_popup("Coursera Auto-Complete — License Required", msg)
        sys.exit(1)
    return msg


if __name__ == "__main__":
    lic = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("license.lic")
    print(require_valid_license(lic))
