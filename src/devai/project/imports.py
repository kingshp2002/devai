"""Import extraction and a local import graph.

Answers "what does this file depend on" and "what breaks if I change it" —
the missing piece before an agent can reason about a codebase structure.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path

from devai.project.scanner import iter_project_files, read_text_file

_PY_FROM = re.compile(r"^\s*from\s+(\.*[\w.]*)\s+import\s+(.+)$", re.MULTILINE)
#: Horizontal whitespace only: ``\s`` would swallow the next ``import`` line.
_PY_IMPORT = re.compile(r"^[ \t]*import[ \t]+([\w., \t]+)$", re.MULTILINE)
_JS_FROM = re.compile(r"""\bfrom\s+['"]([^'"]+)['"]""")
_JS_REQUIRE = re.compile(r"""\brequire\(\s*['"]([^'"]+)['"]\s*\)""")


@dataclass(slots=True)
class ImportGraph:
    """Local file-to-file edges plus what each file imports from outside."""

    edges: dict[str, set[str]] = field(default_factory=dict)
    external: dict[str, set[str]] = field(default_factory=dict)

    def add_edge(self, source: str, target: str) -> None:
        self.edges.setdefault(source, set()).add(target)

    def add_external(self, source: str, module: str) -> None:
        root = module.split(".")[0]
        if root:
            self.external.setdefault(source, set()).add(root)

    def dependencies(self, path: str) -> list[str]:
        return sorted(self.edges.get(path, set()))

    def dependents(self, path: str) -> list[str]:
        return sorted(source for source, targets in self.edges.items() if path in targets)

    def external_modules(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for modules in self.external.values():
            for module in modules:
                counts[module] = counts.get(module, 0) + 1
        return dict(sorted(counts.items(), key=lambda item: -item[1]))

    def to_dict(self) -> dict[str, object]:
        return {
            "edges": {k: sorted(v) for k, v in sorted(self.edges.items())},
            "external": {k: sorted(v) for k, v in sorted(self.external.items())},
        }


def extract_python_imports(text: str) -> list[tuple[str, list[str]]]:
    """``(module, names)`` pairs from a Python source string."""
    found: list[tuple[str, list[str]]] = []
    for module, names in _PY_FROM.findall(text):
        cleaned = [n.strip().split(" as ")[0] for n in names.strip("() \n").split(",") if n.strip()]
        found.append((module.strip(), cleaned))
    for group in _PY_IMPORT.findall(text):
        for module in group.split(","):
            module = module.strip().split(" as ")[0].strip()
            if module:
                found.append((module, []))
    return found


def extract_js_imports(text: str) -> list[str]:
    return [*_JS_FROM.findall(text), *_JS_REQUIRE.findall(text)]


def _resolve_python_module(module: str, source: str, known: set[str]) -> str | None:
    """Map ``pkg.mod`` or a relative import to a project-relative file path."""
    if module.startswith("."):
        level = len(module) - len(module.lstrip("."))
        tail = module.lstrip(".")
        base = Path(source).parent
        for _ in range(max(0, level - 1)):
            base = base.parent
        parts = [p for p in tail.split(".") if p]
        candidate_base = (base / Path(*parts)).as_posix() if parts else base.as_posix()
    else:
        candidate_base = module.replace(".", "/")

    for candidate in (f"{candidate_base}.py", f"{candidate_base}/__init__.py"):
        normalized = candidate.lstrip("./")
        if normalized in known:
            return normalized
    return None


def _resolve_js_module(module: str, source: str, known: set[str]) -> str | None:
    if not module.startswith("."):
        return None
    base = (Path(source).parent / module).as_posix()
    parts: list[str] = []
    for part in Path(base).parts:
        if part == "..":
            if parts:
                parts.pop()
        elif part != ".":
            parts.append(part)
    stem = "/".join(parts)
    for suffix in (
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        "/index.ts",
        "/index.tsx",
        "/index.js",
        "/index.jsx",
    ):
        candidate = f"{stem}{suffix}"
        if candidate in known:
            return candidate
    return None


def top_level_local_imports(text: str, rel: str, known: set[str]) -> set[str]:
    """Local modules imported at module top level (not inside a function).

    Function-level imports are a legitimate way to break a cycle, so only
    module-level imports may be used to claim a circular import.
    """
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return set()
    found: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                target = _resolve_python_module(alias.name, rel, known)
                if target:
                    found.add(target)
        elif isinstance(node, ast.ImportFrom):
            module = "." * (node.level or 0) + (node.module or "")
            if not module or module == "." * (node.level or 0):
                continue
            target = _resolve_python_module(module, rel, known)
            if target:
                found.add(target)
                continue
            for alias in node.names:
                candidate = _resolve_python_module(f"{module}.{alias.name}", rel, known)
                if candidate:
                    found.add(candidate)
    return found


def has_import_path(graph: ImportGraph, start: str, goal: str) -> bool:
    """Is ``start`` transitively importing ``goal`` in the local graph?"""
    if start == goal:
        return True
    seen = {start}
    queue = [start]
    while queue:
        current = queue.pop()
        for target in graph.edges.get(current, set()):
            if target == goal:
                return True
            if target not in seen:
                seen.add(target)
                queue.append(target)
    return False


def build_top_level_graph(
    root: Path, *, files: list[Path] | None = None, max_file_kb: int = 512
) -> ImportGraph:
    """Import graph built from module-level imports only (cycle evidence)."""
    root = Path(root).resolve()
    files = files if files is not None else iter_project_files(root, max_file_kb=max_file_kb)
    known = {path.relative_to(root).as_posix() for path in files}
    graph = ImportGraph()
    for path in files:
        if path.suffix != ".py":
            continue
        rel = path.relative_to(root).as_posix()
        try:
            text = read_text_file(path, max_bytes=200_000)
        except (OSError, ValueError):
            continue
        for target in top_level_local_imports(text, rel, known):
            if target != rel:
                graph.add_edge(rel, target)
            graph.edges.setdefault(rel, set())
    return graph


def build_import_graph(
    root: Path, *, files: list[Path] | None = None, max_file_kb: int = 512
) -> ImportGraph:
    """Parse every source file once and link local imports."""
    root = Path(root).resolve()
    files = files if files is not None else iter_project_files(root, max_file_kb=max_file_kb)
    known = {path.relative_to(root).as_posix() for path in files}
    graph = ImportGraph()

    for path in files:
        rel = path.relative_to(root).as_posix()
        suffix = path.suffix.lower()
        if suffix not in {".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}:
            continue
        try:
            text = read_text_file(path, max_bytes=200_000)
        except (OSError, ValueError):
            continue
        if suffix in {".py", ".pyi"}:
            for module, _names in extract_python_imports(text):
                target = _resolve_python_module(module, rel, known)
                if target and target != rel:
                    graph.add_edge(rel, target)
                elif not module.startswith("."):
                    graph.add_external(rel, module)
        else:
            for module in extract_js_imports(text):
                target = _resolve_js_module(module, rel, known)
                if target and target != rel:
                    graph.add_edge(rel, target)
                elif not module.startswith("."):
                    graph.add_external(rel, module)
    return graph
