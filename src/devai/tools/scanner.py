"""Project scan exposed as a tool so the agent can orient itself."""

from __future__ import annotations

from devai.project.scanner import scan_project
from devai.security.policy import Permission
from devai.tools.base import Tool, ToolResult


class ProjectScanTool(Tool):
    name = "project_scan"
    description = "Summarise the project: languages, frameworks, config files, dependencies, tree."
    permission = Permission.READ
    args_hint = "{}"

    def run(self) -> ToolResult:
        profile = scan_project(self.context.project_root)
        lines = [
            f"root: {profile.root}",
            f"languages: {', '.join(f'{k} ({v})' for k, v in profile.languages.items()) or 'none'}",
            f"frameworks: {', '.join(profile.frameworks) or 'none'}",
            f"files: {profile.stats.get('files', 0)}, lines: {profile.stats.get('lines', 0)}, "
            f"tests: {profile.stats.get('tests', 0)}",
            f"entry points: {', '.join(profile.entry_points) or 'none'}",
            f"config: {', '.join(profile.important_files) or 'none'}",
            f"git: {profile.git}",
            "",
            "tree:",
            *[f"  {line}" for line in profile.tree],
        ]
        if profile.warnings:
            lines += ["", "warnings:", *[f"  - {w}" for w in profile.warnings]]
        return ToolResult.success("\n".join(lines), profile=profile.to_dict())
