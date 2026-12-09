"""Tool contract shared by every capability the agent may call."""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from devai.config import PROJECT_ROOT, Settings, get_settings
from devai.db.connection import default_db_path
from devai.errors import DevAIError, ToolError
from devai.security.audit import AuditEvent, AuditLog
from devai.security.backup import SnapshotManager
from devai.security.policy import Permission, SecurityPolicy


@dataclass(slots=True)
class ToolResult:
    """Uniform result: never raise out of a tool, always explain."""

    ok: bool
    output: str = ""
    error: str = ""
    data: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def success(cls, output: str = "", **data: Any) -> ToolResult:
        return cls(ok=True, output=output, data=data)

    @classmethod
    def failure(cls, error: str, **data: Any) -> ToolResult:
        return cls(ok=False, error=error, data=data)

    def as_text(self, *, max_chars: int = 6000) -> str:
        body = self.output if self.ok else f"ERROR: {self.error}"
        if len(body) > max_chars:
            body = body[:max_chars] + f"\n... [{len(body) - max_chars} chars truncated]"
        return body


@dataclass
class ToolContext:
    """Everything a tool needs; built once per process/session."""

    settings: Settings
    policy: SecurityPolicy
    audit: AuditLog
    snapshots: SnapshotManager
    db_path: Path
    project_root: Path = PROJECT_ROOT

    @classmethod
    def build(
        cls,
        *,
        settings: Settings | None = None,
        approver: Callable[..., bool] | None = None,
        project_root: Path | None = None,
    ) -> ToolContext:
        settings = settings or get_settings()
        settings.ensure_dirs()
        db_path = default_db_path(settings)
        root = (project_root or PROJECT_ROOT).resolve()
        # Relative tool paths must resolve against the analysed project.
        policy = SecurityPolicy(settings, approver=approver, base=root)
        return cls(
            settings=settings,
            policy=policy,
            audit=AuditLog(db_path, logger=logging.getLogger("devai.audit")),
            snapshots=SnapshotManager(
                settings.data_path / "snapshots",
                db_path=db_path,
                max_snapshots=settings.snapshot_limit,
            ),
            db_path=db_path,
            project_root=root,
        )


class Tool(ABC):
    """One capability with an explicit minimum permission."""

    name: str = "tool"
    description: str = ""
    permission: Permission = Permission.READ
    #: JSON-schema-ish hint for the model prompt; keeps prompts short.
    args_hint: str = ""

    def __init__(self, context: ToolContext) -> None:
        self.context = context

    @abstractmethod
    def run(self, **kwargs: Any) -> ToolResult: ...

    def spec(self) -> dict[str, str]:
        return {
            "name": self.name,
            "description": self.description,
            "permission": self.permission.value,
            "args": self.args_hint,
        }

    # --- helpers ----------------------------------------------------------
    def _resolve(self, path: str, *, must_exist: bool = False) -> Path:
        return self.context.policy.resolve(path, must_exist=must_exist)

    def relative(self, path: Path) -> str:
        return self.context.policy.relative(path)


class ToolRegistry:
    """Name -> tool, with auditing and uniform error handling."""

    def __init__(self, context: ToolContext, *, logger: logging.Logger | None = None) -> None:
        self.context = context
        self.logger = logger or logging.getLogger("devai.tools")
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> Tool:
        self._tools[tool.name] = tool
        return tool

    def register_defaults(self) -> ToolRegistry:
        """Register the full built-in toolset."""
        from devai.tools.deps import DependencyAnalyzerTool
        from devai.tools.format import CodeFormatterTool
        from devai.tools.fs import (
            CodeSearchTool,
            FileReadTool,
            FileReplaceTool,
            FileWriteTool,
            GlobTool,
            ListDirTool,
        )
        from devai.tools.git import CheckpointTool, GitAnalyzerTool, GitCommitTool
        from devai.tools.python_exec import PythonExecTool
        from devai.tools.quality import QualityCheckTool
        from devai.tools.scanner import ProjectScanTool
        from devai.tools.shell import TerminalExecutorTool
        from devai.tools.tests import TestRunnerTool

        for tool_cls in (
            FileReadTool,
            ListDirTool,
            GlobTool,
            CodeSearchTool,
            FileWriteTool,
            FileReplaceTool,
            TerminalExecutorTool,
            PythonExecTool,
            TestRunnerTool,
            GitAnalyzerTool,
            CheckpointTool,
            GitCommitTool,
            DependencyAnalyzerTool,
            CodeFormatterTool,
            QualityCheckTool,
            ProjectScanTool,
        ):
            self.register(tool_cls(self.context))
        return self

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def specs(self) -> list[dict[str, str]]:
        return [self._tools[name].spec() for name in self.names()]

    def prompt_help(self) -> str:
        lines = []
        for spec in self.specs():
            args = f" args: {spec['args']}" if spec["args"] else ""
            lines.append(f"- {spec['name']} [{spec['permission']}]: {spec['description']}{args}")
        return "\n".join(lines)

    def execute(self, name: str, args: dict[str, Any] | None = None) -> ToolResult:
        """Run a tool exactly once; audit the attempt and the outcome."""
        args = dict(args or {})
        tool = self.get(name)
        if tool is None:
            self.context.audit.record(
                AuditEvent(action="call", tool=name, allowed=False, reason="unknown tool")
            )
            return ToolResult.failure(
                f"unknown tool: {name} (available: {', '.join(self.names())})"
            )

        try:
            result = tool.run(**args)
        except (DevAIError, FileNotFoundError, ValueError) as exc:
            result = ToolResult.failure(str(exc))
        except TypeError as exc:
            result = ToolResult.failure(f"bad arguments for {name}: {exc}")
        except Exception as exc:  # a broken tool must not kill the agent
            self.logger.exception("tool %s crashed", name)
            result = ToolResult.failure(f"{name} crashed: {exc}")

        self.context.audit.record(
            AuditEvent(
                action="tool",
                tool=name,
                permission=tool.permission.value,
                path=str(args.get("path", "")),
                command=str(args.get("command", "")),
                allowed=result.ok,
                reason="" if result.ok else result.error[:300],
                detail=str({k: v for k, v in args.items() if k in {"path", "pattern", "query"}}),
            )
        )
        return result


def ensure_tool_ok(result: ToolResult) -> str:
    """Raise :class:`ToolError` for a failed result, else return its output."""
    if not result.ok:
        raise ToolError(result.error)
    return result.output
