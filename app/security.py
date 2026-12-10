"""Security utilities: path traversal prevention, log redaction, and rotating logs."""

from __future__ import annotations

import logging
import re
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

_LOGGER_LOCK = threading.Lock()

_SENSITIVE_PATTERNS = [
    (re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r'(["\']?(?:Set-)?Cookie["\']?\s*:\s*["\']?)[^\r\n"\']+', re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r'(["\']?Authorization["\']?\s*:\s*["\']?)[^\r\n"\']+', re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"((?:CAUTH|CSRF3-Token)\s*=\s*)[^;\s\"'<>]+", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(https?://[^/\s:@]+:)[^@\s/]+(@)", re.IGNORECASE), r"\1[REDACTED]\2"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"), "[REDACTED]"),
    (
        re.compile(
            r'(["\']?(?:password|passwd|pwd|secret|token|apikey|api_key)["\']?\s*[=:]\s*")[^"]+(")',
            re.IGNORECASE,
        ),
        r"\1[REDACTED]\2",
    ),
    (
        re.compile(
            r'(["\']?(?:password|passwd|pwd|secret|token|apikey|api_key)["\']?\s*[=:]\s*["\']?)[^"\'\s,;}\]]+',
            re.IGNORECASE,
        ),
        r"\1[REDACTED]",
    ),
    (
        re.compile(
            r"([?&](?:Signature|Key-Pair-Id|Policy|X-Amz-Signature|X-Amz-Security-Token|X-Amz-Credential|X-Goog-Signature|AWSAccessKeyId|access_token|id_token|refresh_token|session_id|auth_token|token)=)[^&\s\"'<>]+",
            re.IGNORECASE,
        ),
        r"\1[REDACTED]",
    ),
]


def redact_sensitive(text: str | None) -> str:
    """Redact credentials, tokens, and cookies from log messages."""
    result = str(text or "")
    for pattern, repl in _SENSITIVE_PATTERNS:
        result = pattern.sub(repl, result)
    return result


def safe_resolve_under(base_dir: Path, *parts: str) -> Path:
    """
    Resolve a path under base_dir and block any path traversal outside base_dir.
    Raises ValueError if the target escapes base_dir.
    """
    base_resolved = base_dir.resolve()
    target = base_resolved.joinpath(*parts).resolve()
    if target != base_resolved and base_resolved not in target.parents:
        raise ValueError(f"Path traversal blocked: '{target}' is outside '{base_resolved}'")
    return target


def get_rotating_logger(log_dir: Path) -> logging.Logger:
    """Return a rotating file logger (1 MB x 3 backups)."""
    log_dir.mkdir(parents=True, exist_ok=True)
    with _LOGGER_LOCK:
        logger = logging.getLogger("coursera_study_manager")
        logger.propagate = False
        if not logger.handlers:
            logger.setLevel(logging.INFO)
            handler = RotatingFileHandler(
                log_dir / "app.log", maxBytes=1024 * 1024, backupCount=3, encoding="utf-8"
            )
            handler.setFormatter(logging.Formatter("[%(asctime)s] [%(levelname)s] %(message)s"))
            logger.addHandler(handler)
        return logger
