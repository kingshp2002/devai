"""Dependency analysis: declared vs actually imported.

Heuristic on purpose: Python imports can be dynamic, so the report is framed as
"worth checking", not as truth.  It still catches the common cases (typo'd
package, declared-but-unused dependency, missing requirement).
"""

from __future__ import annotations

import sys

from devai.project.imports import build_import_graph
from devai.project.scanner import scan_project
from devai.security.policy import Permission
from devai.tools.base import Tool, ToolResult

_STDLIB = set(sys.stdlib_module_names)


def _normalize(name: str) -> str:
    return name.lower().replace("-", "_").split("==")[0].split(">=")[0].split("[")[0].strip()


class DependencyAnalyzerTool(Tool):
    name = "dependency_audit"
    description = "Compare declared dependencies with imports; flags missing/unused packages."
    permission = Permission.READ
    args_hint = "{}"

    def run(self) -> ToolResult:
        root = self.context.project_root
        profile = scan_project(root, include_tree=False)
        graph = build_import_graph(root)

        declared: dict[str, str] = {}
        for source, items in profile.dependencies.items():
            for item in items:
                declared[_normalize(item)] = source

        imported = graph.external_modules()
        external = {name: count for name, count in imported.items() if name.lower() not in _STDLIB}

        missing = sorted(name for name in external if name.lower() not in declared)
        unused = sorted(name for name in declared if name not in external)

        lines = [
            f"dependencies for {profile.name}",
            f"declared: {len(declared)} | imported (non-stdlib): {len(external)}",
            "",
            "declared:",
            *[f"  - {name} ({source})" for name, source in sorted(declared.items())],
            "",
            "imported but not declared (verify):",
            *[f"  - {name} ({external[name]} files)" for name in missing[:20]],
            "",
            "declared but not imported (possibly unused):",
            *[f"  - {name}" for name in unused[:20]],
        ]
        if not profile.dependencies:
            lines.append("\n(no dependency manifest found)")
        return ToolResult.success(
            "\n".join(lines),
            missing=missing[:50],
            unused=unused[:50],
            declared=sorted(declared),
        )
