"""Terminal execution with validation, approval, timeout and output caps."""

from __future__ import annotations

import os
import signal
import subprocess
from pathlib import Path

from devai.errors import ApprovalDenied, SecurityError
from devai.security.audit import AuditEvent
from devai.security.policy import Permission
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
    command: str,
    *,
    cwd: Path,
    timeout: float,
    use_shell: bool = True,
) -> tuple[int, str, str, bool]:
    """Run a command; returns ``(returncode, stdout, stderr, timed_out)``."""
    process = subprocess.Popen(
        command if use_shell else command.split(),
        shell=use_shell,
        cwd=str(cwd),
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
        "Run a shell command in the project. Read-only commands run directly; "
        "anything else needs approval. No sudo, no device writes."
    )
    permission = Permission.EXEC
    args_hint = '{"command": "python -m pytest -q", "cwd": ".", "timeout": 120}'

    def run(self, command: str, cwd: str = ".", timeout: int | None = None) -> ToolResult:
        risk = self.context.policy.validate_command(command)
        if risk.level == "blocked":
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
                    command=command,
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
        code, stdout, stderr, timed_out = run_command(command, cwd=workdir, timeout=limit)
        combined = (stdout + ("\n" + stderr if stderr.strip() else "")).strip()
        if len(combined) > MAX_OUTPUT_CHARS:
            combined = combined[:MAX_OUTPUT_CHARS] + "\n... [output truncated]"
        ok = code == 0 and not timed_out
        header = f"$ {command}  (exit {code}{', timed out' if timed_out else ''})"
        body = f"{header}\n{combined}" if combined else header
        if ok:
            return ToolResult.success(body, exit_code=code, stdout=stdout[:MAX_OUTPUT_CHARS])
        return ToolResult.failure(body, exit_code=code, stdout=stdout[:MAX_OUTPUT_CHARS])
