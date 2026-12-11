"""In-process Windows Hardware ID (HWID) collector (<2ms, zero PowerShell spawns, zero admin)."""

from __future__ import annotations

import ctypes
import hashlib
import os
import platform
import struct
import sys

# Generic OEM placeholder values that must NEVER be used as unique hardware signals
_GENERIC_PLACEHOLDERS = {
    "",
    "none",
    "n/a",
    "na",
    "default string",
    "to be filled by o.e.m.",
    "system serial number",
    "system product name",
    "chassis serial number",
    "base board serial number",
    "not specified",
    "not applicable",
    "0",
    "00000000",
    "00000000-0000-0000-0000-000000000000",
    "ffffffff-ffff-ffff-ffff-ffffffffffff",
    "03000200-0400-0500-0006-000700080009",
}


def _clean_signal(raw: str) -> str:
    val = str(raw or "").strip()
    if val.lower() in _GENERIC_PLACEHOLDERS or len(val) < 4:
        return ""
    if set(val.replace("-", "")) <= {"0", "f", "F", "x", "X", " "}:
        return ""
    return val.upper()


def _read_reg_value(subkey: str, value_name: str) -> str:
    if sys.platform != "win32":
        return ""
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            subkey,
            0,
            winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
        ) as key:
            val, _ = winreg.QueryValueEx(key, value_name)
            return _clean_signal(str(val))
    except Exception:
        return ""


def _read_smbios_signals() -> tuple[str, str]:
    """Read SMBIOS Type 1 (System UUID) & Type 2 (BaseBoard Serial) via kernel32.GetSystemFirmwareTable."""
    if sys.platform != "win32":
        return "", ""
    try:
        kernel32 = ctypes.windll.kernel32
        provider = 0x52534D42  # 'RSMB'
        size = kernel32.GetSystemFirmwareTable(provider, 0, None, 0)
        if not size or size < 16:
            return "", ""
        buf = ctypes.create_string_buffer(size)
        written = kernel32.GetSystemFirmwareTable(provider, 0, buf, size)
        if not written or written < 16:
            return "", ""
        raw = buf.raw[:written]
        # RawSMBIOSData header is 8 bytes: Used20CallingMethod(1), Major(1), Minor(1), DmiRev(1), Length(4)
        table_len = struct.unpack_from("<I", raw, 4)[0]
        data = raw[8 : 8 + table_len]

        system_uuid = ""
        baseboard_serial = ""
        idx = 0
        n = len(data)
        while idx + 4 <= n:
            stype = data[idx]
            slen = data[idx + 1]
            if slen < 4 or idx + slen > n:
                break
            formatted = data[idx : idx + slen]
            # Parse null-terminated string table right after formatted section
            s_idx = idx + slen
            strings: list[str] = []
            while s_idx < n:
                if data[s_idx] == 0:
                    if not strings and s_idx + 1 < n and data[s_idx + 1] == 0:
                        s_idx += 2
                        break
                    s_idx += 1
                    break
                end = data.find(b"\x00", s_idx)
                if end == -1:
                    s_idx = n
                    break
                strings.append(data[s_idx:end].decode("ascii", errors="ignore").strip())
                s_idx = end + 1
                if s_idx < n and data[s_idx] == 0:
                    s_idx += 1
                    break

            if stype == 1 and slen >= 24 and not system_uuid:
                uuid_bytes = formatted[8:24]
                if len(uuid_bytes) == 16:
                    d1, d2, d3 = struct.unpack_from("<IHH", uuid_bytes, 0)
                    d4 = uuid_bytes[8:10].hex().upper()
                    d5 = uuid_bytes[10:16].hex().upper()
                    cand = f"{d1:08X}-{d2:04X}-{d3:04X}-{d4}-{d5}"
                    system_uuid = _clean_signal(cand)
            elif stype == 2 and slen >= 8 and not baseboard_serial:
                serial_idx = formatted[7]
                raw_serial = strings[serial_idx - 1] if 1 <= serial_idx <= len(strings) else ""
                baseboard_serial = _clean_signal(raw_serial)
            elif stype == 127:
                break

            idx = s_idx
        return system_uuid, baseboard_serial
    except Exception:
        return "", ""


def collect_hardware_signals() -> dict[str, str]:
    """Collect stable, non-generic device hardware signals in-process (<2ms)."""
    system_uuid, baseboard_serial = _read_smbios_signals()
    return {
        "machine_guid": _read_reg_value(r"SOFTWARE\Microsoft\Cryptography", "MachineGuid"),
        "hw_config": _read_reg_value(r"SYSTEM\HardwareConfig", "LastConfig"),
        "system_uuid": system_uuid,
        "baseboard_serial": baseboard_serial,
    }


def hash_signals(signals: dict[str, str], app_salt: str = "QAMAR-CSM-RO-V2") -> dict[str, str]:
    """Hash each non-empty signal individually so M-of-N verification survives minor BIOS/OS updates."""
    hashed: dict[str, str] = {}
    for key, val in sorted(signals.items()):
        if val:
            hashed[key] = hashlib.sha256(f"{app_salt}|{key}|{val}".encode("utf-8")).hexdigest()[:24]
    return hashed


def get_hardware_id(app_salt: str = "QAMAR-CSM-RO-V2") -> str:
    """Return a clean 16-char display Device ID (XXXX-XXXX-XXXX-XXXX) for this machine."""
    signals = collect_hardware_signals()
    parts = [app_salt, *(signals[k] for k in sorted(signals))]
    if not any(parts[1:]):
        parts.append(f"{platform.node()}|{os.environ.get('PROCESSOR_IDENTIFIER', '')}")
    digest = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest().upper()
    return f"{digest[0:4]}-{digest[4:8]}-{digest[8:12]}-{digest[12:16]}"


if __name__ == "__main__":
    print(get_hardware_id())
