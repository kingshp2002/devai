"""Append-only audit trail for every tool invocation.

The table lives in the same SQLite file as memory so a single backup keeps the
whole story.  Details are redacted before they are stored.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from devai.db.connection import default_db_path
from devai.logging_setup import redact

_MAX_DETAIL = 2000


@dataclass(slots=True)
class AuditEvent:
    action: str
    tool: str = ""
    permission: str = ""
    path: str = ""
    command: str = ""
    allowed: bool = True
    reason: str = ""
    detail: str = ""
    actor: str = "agent"


class AuditLog:
    """Writes audit events to SQLite and to the ``devai.audit`` logger."""

    def __init__(self, db_path: Path | str | None = None, *, logger: logging.Logger | None = None):
        self.db_path = Path(db_path) if db_path is not None else default_db_path()
        self.logger = logger or logging.getLogger("devai.audit")

    def record(self, event: AuditEvent) -> int | None:
        detail = redact(event.detail)[:_MAX_DETAIL]
        reason = redact(event.reason)[:500]
        try:
            from devai.db.connection import session

            with session(self.db_path) as conn:
                cursor = conn.execute(
                    "INSERT INTO audit_log"
                    "(actor, action, tool, permission, path, command, allowed, reason, detail)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        event.actor,
                        event.action,
                        event.tool,
                        event.permission,
                        event.path,
                        redact(event.command)[:500],
                        int(event.allowed),
                        reason,
                        detail,
                    ),
                )
                row_id = int(cursor.lastrowid or 0)
        except Exception as exc:  # never let logging break a tool
            self.logger.warning("audit write failed: %s", exc)
            row_id = None
        level = logging.INFO if event.allowed else logging.WARNING
        self.logger.log(
            level,
            "%s tool=%s perm=%s allowed=%s path=%s cmd=%s %s",
            event.action,
            event.tool or "-",
            event.permission or "-",
            event.allowed,
            event.path or "-",
            redact(event.command) or "-",
            reason,
        )
        return row_id

    def recent(self, limit: int = 20, *, only_denied: bool = False) -> list[dict[str, object]]:
        if limit <= 0:
            return []
        sql = "SELECT * FROM audit_log"
        if only_denied:
            sql += " WHERE allowed = 0"
        sql += " ORDER BY id DESC LIMIT ?"
        try:
            from devai.db.connection import session

            with session(self.db_path) as conn:
                return [dict(row) for row in conn.execute(sql, (limit,))]
        except Exception as exc:
            self.logger.warning("audit read failed: %s", exc)
            return []

    def count(self) -> int:
        try:
            from devai.db.connection import session

            with session(self.db_path) as conn:
                return int(conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0])
        except Exception:
            return 0
