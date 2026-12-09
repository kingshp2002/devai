"""Formatting/linting via ruff (already a dev dependency)."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

from devai.errors import ApprovalDenied
from devai.security.policy import Permission
from devai.tools.base import Tool, ToolResult
from devai.tools.shell import MAX_OUTPUT_CHARS, run_command


def _ruff_path() -> str | None:
    candidate = Path(sys.executable).parent / "ruff"
    if candidate.is_file():
        return str(candidate)
    return shutil.which("ruff")


class CodeFormatterTool(Tool):
    name = "format_code"
    description = "Run ruff check (or --fix with approval) on a path."
    permission = Permission.EXEC
    args_hint = '{"path": "src", "fix": false, "timeout": 120}'

    def run(self, path: str = ".", fix: bool = False, timeout: int = 120) -> ToolResult:
        ruff = _ruff_path()
        if ruff is None:
            return ToolResult.failure(
                "ruff is not installed; run: .venv/bin/pip install -e '.[dev]'"
            )
        try:
            target = self._resolve(path, must_exist=True)
        except Exception as exc:
            return ToolResult.failure(str(exc))

        command = f"{ruff} check {target} " + ("--fix" if fix else "")
        if fix:
            try:
                self.context.policy.require(
                    Permission.EXEC, "ruff --fix (modifies files)", command=command
                )
            except ApprovalDenied as exc:
                return ToolResult.failure(str(exc))

        code, stdout, stderr, timed_out = run_command(
            command.strip(), cwd=self.context.project_root, timeout=max(5, timeout)
        )
        output = (stdout + ("\n" + stderr if stderr.strip() else "")).strip()
        if len(output) > MAX_OUTPUT_CHARS:
            output = output[:MAX_OUTPUT_CHARS] + "\n... [truncated]"
        if code == 0 and not timed_out:
            return ToolResult.success(output or "ruff: clean", exit_code=code)
        return ToolResult.failure(output or f"ruff exited {code}", exit_code=code)
