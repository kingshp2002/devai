"""Quality gate exposed as a tool.

Static checks (syntax, ruff, imports, types) run without approval because they
only read.  Anything that executes project code — ``manage.py check`` or the
test suite — asks the policy first.
"""

from __future__ import annotations

from typing import Any

from devai.errors import ApprovalDenied
from devai.quality.checks import QualityReport, run_quality
from devai.security.policy import Permission
from devai.tools.base import Tool, ToolResult


class QualityCheckTool(Tool):
    name = "quality_check"
    description = "Run syntax, ruff, import and type checks (and optionally Django checks/tests)."
    permission = Permission.READ
    args_hint = '{"files": ["shop/models.py"], "tests": false}'

    def run(
        self, files: list[str] | None = None, tests: bool = False, timeout: int = 300
    ) -> ToolResult:
        def gate(action: str, command: str) -> None:
            self.context.policy.require(Permission.EXEC, action, command=command)

        try:
            report = run_quality(
                self.context.project_root,
                files=files,
                include_tests=tests,
                timeout=max(10, timeout),
                gate=gate,
            )
        except ApprovalDenied as exc:
            return ToolResult.failure(str(exc))
        except Exception as exc:  # a broken check must not kill the agent
            return ToolResult.failure(f"quality checks crashed: {exc}")

        data: dict[str, Any] = report.to_dict()
        if report.ok and not report.failed:
            return ToolResult.success(report.as_text(), **data)
        return ToolResult.failure(report.as_text(), **data)

    def summarize(self, report: QualityReport) -> str:  # pragma: no cover - helper
        return report.summary()
