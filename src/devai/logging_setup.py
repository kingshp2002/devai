"""Logging configuration for DevAI.

Console output stays human readable; a rotating file log keeps a durable
record of agent activity (required by the security section of the spec).
Secrets are never logged: call :func:`redact` before logging untrusted text.
"""

from __future__ import annotations

import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path

_SECRET_PATTERNS = (
    re.compile(r"(?i)\b(api[_-]?key|token|secret|password|passwd)\b\s*[=:]\s*\S+"),
    re.compile(r"\bsk-[A-Za-z0-9]{12,}\b"),
    re.compile(r"\bghp_[A-Za-z0-9]{20,}\b"),
)

_FORMAT = "%(asctime)s %(levelname)-8s %(name)s: %(message)s"


def redact(text: str) -> str:
    """Mask likely secrets in a string before it reaches a log or a report."""
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub(lambda m: f"{m.group(1) if m.groups() else 'secret'}=***", text)
    return text


def setup_logging(level: str = "INFO", log_dir: Path | None = None) -> logging.Logger:
    """Configure the root logger once and return the DevAI logger."""
    root = logging.getLogger()
    root.setLevel(level.upper())
    if getattr(root, "_devai_configured", False):
        return logging.getLogger("devai")

    console = logging.StreamHandler()
    console.setFormatter(logging.Formatter(_FORMAT))
    root.addHandler(console)

    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            log_dir / "devai.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"
        )
        file_handler.setFormatter(logging.Formatter(_FORMAT))
        root.addHandler(file_handler)

    root._devai_configured = True  # type: ignore[attr-defined]
    return logging.getLogger("devai")
