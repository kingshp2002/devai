"""Terminal execution with validation, approval, timeout and output caps.

Commands are never handed to a shell.  :func:`devai.security.policy.split_command`
turns one plain command into an argv list, that list is classified and approved,
and the same list is what ``subprocess`` starts.  There is therefore no second
interpreter that could disagree with the permission check.
"""

from __future__ import annotations

import os
import signal
import subprocess
from collections.abc import Sequence
from pathlib import Path

from devai.errors import ApprovalDenied, SecurityError
from devai.security.audit import AuditEvent
from devai.security.policy import Permission, split_command
from devai.tools.base import Tool, ToolResult

MAX_OUTPUT_CHARS = 8000
_SECRET_ENV_HINTS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL")


def sanitized_env() -> dict[str, str]:
    """Inherit the environment minus anything that smells like a credential."""
    env: dict[str, str] = {}
    for name, value in os.environ.items():
        upper = name.upper()
        if any(hint in upper for hint in _SECRET_ENV_HINTS):
            continue
        env[name] = value
    return env


def run_command(
    command: str | Sequence[str],
    *,
    cwd: Path,
    timeout: float,
) -> tuple[int, str, str, bool]:
    """Run one command without a shell; returns ``(code, stdout, stderr, timed_out)``.

    A string is parsed with the same conservative parser the security policy uses,
    so validated text and executed argv always match.  The child runs in its own
    session and the whole process group is killed on timeout.
    """
    argv = split_command(command) if isinstance(command, str) else [str(part) for part in command]
    if not argv:
        raise ValueError("empty command")
    process = subprocess.Popen(
        argv,
        shell=False,
        cwd=str(cwd),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=sanitized_env(),
        start_new_session=True,
    )
    try:
        stdout, stderr = process.communicate(timeout=timeout)
        return process.returncode, stdout, stderr, False
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            process.kill()
        stdout, stderr = process.communicate()
        return -1, stdout or "", (stderr or "") + f"\n[timed out after {timeout:.0f}s]", True


class TerminalExecutorTool(Tool):
    name = "terminal"
    description = (
        "Run one plain command (no pipes, no redirection) in the project. "
        "Read-only commands run directly; anything else needs approval. No sudo, "
        "no device writes."
    )
    permission = Permission.EXEC
    args_hint = '{"command": "python -m pytest -q", "cwd": ".", "timeout": 120}'

    def run(self, command: str, cwd: str = ".", timeout: int | None = None) -> ToolResult:
        risk = self.context.policy.validate_command(command)
        if risk.level == "blocked" or not risk.argv:
            self.context.audit.record(
                AuditEvent(
                    action="command",
                    tool=self.name,
                    permission=risk.permission.value,
                    command=command,
                    allowed=False,
                    reason=risk.reason,
                )
            )
            return ToolResult.failure(f"command blocked: {risk.reason}")

        if risk.level == "approval":
            try:
                self.context.policy.require(
                    Permission.EXEC,
                    "run command",
                    detail=risk.reason,
                    command=risk.command_line,
                )
            except ApprovalDenied as exc:
                return ToolResult.failure(str(exc))

        try:
            workdir = self._resolve(cwd, must_exist=True)
        except (SecurityError, FileNotFoundError) as exc:
            return ToolResult.failure(str(exc))
        if not workdir.is_dir():
            return ToolResult.failure(f"cwd is not a directory: {self.relative(workdir)}")

        limit = float(timeout or self.context.settings.command_timeout)
        limit = max(1.0, min(limit, 4 * float(self.context.settings.command_timeout)))
        code, stdout, stderr, timed_out = run_command(
            list(risk.argv), cwd=workdir, timeout=limit
        )
        combined = (stdout + ("\n" + stderr if stderr.strip() else "")).strip()
        if len(combined) > MAX_OUTPUT_CHARS:
            combined = combined[:MAX_OUTPUT_CHARS] + "\n... [output truncated]"
        ok = code == 0 and not timed_out
        header = f"$ {risk.command_line}  (exit {code}{', timed out' if timed_out else ''})"
        body = f"{header}\n{combined}" if combined else header
        if ok:
            return ToolResult.success(body, exit_code=code, stdout=stdout[:MAX_OUTPUT_CHARS])
        return ToolResult.failure(body, exit_code=code, stdout=stdout[:MAX_OUTPUT_CHARS])
