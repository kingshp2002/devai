"""Run a Python snippet in a throwaway file.

This is *not* a sandbox: it runs with the user's permissions.  It is gated by
DANGEROUS approval, a timeout, an output cap and stripped credentials, which is
the right trade-off for a single-user local agent.

The snippet file is deleted on success, on failure and after a timeout, and the
whole process group is killed on timeout so a snippet that starts children cannot
keep running in the background.
"""

from __future__ import annotations

import secrets
import sys

from devai.errors import ApprovalDenied
from devai.security.policy import Permission
from devai.tools.base import Tool, ToolResult
from devai.tools.shell import MAX_OUTPUT_CHARS, run_command

MAX_CODE_CHARS = 40_000


class PythonExecTool(Tool):
    name = "python_exec"
    description = "Run a short Python snippet and return stdout/stderr (requires approval)."
    permission = Permission.DANGEROUS
    args_hint = '{"code": "print(sum(range(10)))", "timeout": 30}'

    def run(self, code: str, timeout: int = 60) -> ToolResult:
        if not code.strip():
            return ToolResult.failure("empty snippet")
        if len(code) > MAX_CODE_CHARS:
            return ToolResult.failure(f"snippet too large ({len(code)} > {MAX_CODE_CHARS} chars)")
        try:
            self.context.policy.require(
                Permission.DANGEROUS,
                "execute python snippet",
                detail=code[:1200],
            )
        except ApprovalDenied as exc:
            return ToolResult.failure(str(exc))

        cache = self.context.settings.data_path / "cache"
        cache.mkdir(parents=True, exist_ok=True)
        script = cache / f"snippet-{secrets.token_hex(4)}.py"
        script.write_text(code, encoding="utf-8")
        limit = max(1, int(timeout))

        try:
            code_, stdout, stderr, timed_out = run_command(
                [sys.executable, str(script)],
                cwd=self.context.project_root,
                timeout=float(limit),
            )
        except (OSError, ValueError) as exc:
            return ToolResult.failure(f"could not start python: {exc}")
        finally:
            # Success, failure and timeout all leave no snippet behind.
            script.unlink(missing_ok=True)

        if timed_out:
            return ToolResult.failure(f"snippet timed out after {limit}s")

        body = (stdout + ("\n" + stderr if stderr.strip() else "")).strip()
        if len(body) > MAX_OUTPUT_CHARS:
            body = body[:MAX_OUTPUT_CHARS] + "\n... [output truncated]"
        header = f"python snippet (exit {code_})"
        if code_ == 0:
            return ToolResult.success(f"{header}\n{body}")
        return ToolResult.failure(f"{header}\n{body}", exit_code=code_)
