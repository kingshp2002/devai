"""Test runner that understands pytest output.

The agent needs a machine-readable verdict ("3 failed, 20 passed"), not a wall
of text, to decide whether its change worked.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from devai.errors import ApprovalDenied, SecurityError
from devai.security.policy import Permission
from devai.tools.base import Tool, ToolResult
from devai.tools.shell import run_command

_SUMMARY = re.compile(
    r"(?P<failed>\d+) failed|(?P<passed>\d+) passed|(?P<errors>\d+) error|(?P<skipped>\d+) skipped"
)


def parse_pytest_summary(output: str) -> dict[str, int]:
    """Extract counts from pytest's final summary line."""
    counts = {"passed": 0, "failed": 0, "errors": 0, "skipped": 0}
    for line in reversed(output.splitlines()):
        if not re.search(r"\b(passed|failed|error|skipped)\b", line):
            continue
        for match in _SUMMARY.finditer(line):
            for key, value in match.groupdict().items():
                if value:
                    counts[key] += int(value)
        break
    return counts


class TestRunnerTool(Tool):
    name = "test_run"
    description = "Run pytest (optionally on a path or with extra args) and summarise results."
    permission = Permission.EXEC
    args_hint = '{"target": "tests/test_core.py", "args": "-q", "timeout": 300}'

    def run(self, target: str = "", args: str = "-q", timeout: int = 300) -> ToolResult:
        project = self.context.project_root
        command_parts = [sys.executable, "-m", "pytest", args.strip() or "-q"]
        if target:
            try:
                resolved = self._resolve(target, must_exist=True)
            except (SecurityError, FileNotFoundError) as exc:
                return ToolResult.failure(str(exc))
            command_parts.append(str(resolved.relative_to(project)))
        command = " ".join(command_parts)

        try:
            self.context.policy.require(Permission.EXEC, "run tests", command=command)
        except ApprovalDenied as exc:
            return ToolResult.failure(str(exc))

        code, stdout, stderr, timed_out = run_command(command, cwd=project, timeout=max(5, timeout))
        output = (stdout + ("\n" + stderr if stderr.strip() else "")).strip()
        counts = parse_pytest_summary(output)
        verdict = "timed out" if timed_out else ("passed" if code == 0 else "failed")
        if any(counts.values()):
            summary = (
                f"tests {verdict}: {counts['passed']} passed, {counts['failed']} failed, "
                f"{counts['errors']} errors, {counts['skipped']} skipped (exit {code})"
            )
        else:
            # ``-q`` on top of the project's own ``addopts`` makes pytest drop
            # its summary line; the exit code is then the only verdict.
            summary = (
                f"tests {verdict} (exit {code}); pytest printed no summary line "
                "(double -q), counts unknown"
            )
        tail = "\n".join(output.splitlines()[-40:])
        if code == 0 and not timed_out:
            return ToolResult.success(f"{summary}\n{tail}", **counts, exit_code=code)
        return ToolResult.failure(f"{summary}\n{tail}", **counts, exit_code=code)

    def _resolve(self, target: str) -> Path:
        return self.context.policy.resolve(target, must_exist=True)
