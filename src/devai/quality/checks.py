"""Coding-quality checks: syntax, ruff, imports, types, Django and pytest.

All checks are read-only except the ones that run the project's own tooling
(``manage.py check``, mypy, pytest); the caller decides whether that needs
approval.  Every check reports ``pass`` / ``fail`` / ``skipped`` /
``unavailable`` instead of pretending a missing tool passed.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from devai.project.imports import (
    build_import_graph,
    build_top_level_graph,
    extract_python_imports,
    has_import_path,
    top_level_local_imports,
)
from devai.tools.tests import parse_pytest_summary

MAX_DETAIL = 4000
_SKIP_DIRS = {".venv", "venv", "node_modules", "__pycache__", ".git"}


@dataclass(slots=True)
class CheckResult:
    name: str
    status: str  # pass | fail | skipped | unavailable
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.status in {"pass", "skipped", "unavailable"}

    def to_dict(self) -> dict[str, object]:
        return {"name": self.name, "status": self.status, "detail": self.detail[:MAX_DETAIL]}

    def line(self) -> str:
        first = self.detail.splitlines()[0] if self.detail else ""
        return f"[{self.status.upper():11}] {self.name}: {first}"


@dataclass(slots=True)
class QualityReport:
    root: str
    checks: list[CheckResult] = field(default_factory=list)

    @property
    def failed(self) -> list[CheckResult]:
        return [check for check in self.checks if check.status == "fail"]

    @property
    def ok(self) -> bool:
        return not self.failed

    @property
    def ran(self) -> bool:
        """Did at least one check really execute and pass?"""
        return any(check.status == "pass" for check in self.checks)

    @property
    def verified(self) -> bool:
        """Verified means: a check ran, none failed.

        ``ok`` alone is not enough: a report whose checks were all skipped or
        unavailable (no approval, no tool) is not evidence that the code works.
        """
        return not self.failed and self.ran

    def summary(self) -> str:
        counts: dict[str, int] = {}
        for check in self.checks:
            counts[check.status] = counts.get(check.status, 0) + 1
        parts = ", ".join(f"{count} {status}" for status, count in sorted(counts.items()))
        if self.failed:
            verdict = "FAIL"
        elif self.ran:
            verdict = "PASS"
        else:
            verdict = "NOT VERIFIED"
        return f"quality {verdict} ({parts})"

    def to_dict(self) -> dict[str, object]:
        return {
            "root": self.root,
            "ok": self.ok,
            "verified": self.verified,
            "summary": self.summary(),
            "checks": [check.to_dict() for check in self.checks],
        }

    def as_text(self) -> str:
        lines = [self.summary()]
        for check in self.checks:
            lines.append(check.line())
            if check.status == "fail" and check.detail:
                lines.extend(f"    {row}" for row in check.detail.splitlines()[:12])
        return "\n".join(lines)


# ------------------------------------------------------------------ syntax ----
def validate_syntax(text: str, filename: str = "<string>") -> tuple[bool, str]:
    """Parse Python source without executing it; return ``(ok, message)``."""
    try:
        ast.parse(text, filename=filename)
    except SyntaxError as exc:
        location = f"line {exc.lineno}" if exc.lineno else "unknown line"
        return False, f"{exc.msg} at {location}"
    return True, ""


@dataclass(frozen=True, slots=True)
class Definition:
    name: str
    kind: str  # function | class | method
    start_line: int
    end_line: int
    signature: str = ""


def python_definitions(text: str) -> list[Definition]:
    """Top-level functions/classes and their line ranges (AST, no execution)."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    found: list[Definition] = []

    def visit(node: ast.AST, prefix: str = "", parent_kind: str = "") -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                signature = f"class {prefix}{child.name}"
                found.append(
                    Definition(
                        name=f"{prefix}{child.name}",
                        kind="class",
                        start_line=child.lineno,
                        end_line=getattr(child, "end_lineno", child.lineno) or child.lineno,
                        signature=signature,
                    )
                )
                visit(child, prefix=f"{prefix}{child.name}.", parent_kind="class")
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                args = [arg.arg for arg in child.args.args]
                keyword = "async " if isinstance(child, ast.AsyncFunctionDef) else ""
                signature = f"{keyword}def {prefix}{child.name}({', '.join(args)})"
                found.append(
                    Definition(
                        name=f"{prefix}{child.name}",
                        kind="method" if parent_kind == "class" else "function",
                        start_line=child.lineno,
                        end_line=getattr(child, "end_lineno", child.lineno) or child.lineno,
                        signature=signature,
                    )
                )
                visit(child, prefix=prefix, parent_kind=child.name)
            else:
                visit(child, prefix=prefix, parent_kind=parent_kind)

    visit(tree)
    return sorted(found, key=lambda item: item.start_line)


def extract_definition_source(text: str, definition: Definition) -> str:
    lines = text.splitlines()
    return "\n".join(lines[definition.start_line - 1 : definition.end_line])


def module_level_names(text: str) -> set[str] | None:
    """Names a module exports at top level, or ``None`` when it does not parse."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names.update(target.id for target in node.targets if isinstance(target, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        elif isinstance(node, ast.Import):
            names.update(alias.asname or alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.update(alias.asname or alias.name for alias in node.names)
    return names


def duplicate_definitions(text: str) -> set[str]:
    """Names defined more than once in the same scope (AST, no execution).

    Catches the classic small-model rewrite that appends a second ``class
    Product`` instead of editing the first one: it still parses, so syntax
    validation alone would accept it.
    """
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return set()
    found: set[str] = set()

    def scan(body: list[ast.stmt], prefix: str = "") -> None:
        seen: set[str] = set()
        for node in body:
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                name = f"{prefix}{node.name}"
                if name in seen:
                    found.add(name)
                seen.add(name)
                if isinstance(node, ast.ClassDef):
                    scan(node.body, prefix=f"{node.name}.")

    scan(tree.body)
    return found


def _resolve_import_file(
    root: Path, source: Path, module: str, level: int
) -> Path | None:
    """Map an import to a local ``.py`` file under ``root``, or ``None``."""
    parts = [part for part in module.split(".") if part]
    if level:
        base = source.parent
        for _ in range(level - 1):
            base = base.parent
        candidate = base.joinpath(*parts)
    elif parts:
        candidate = Path(root).joinpath(*parts)
    else:
        return None
    for option in (candidate.with_suffix(".py"), candidate / "__init__.py"):
        try:
            option.resolve().relative_to(Path(root).resolve())
        except (ValueError, OSError):
            continue
        if option.is_file():
            return option
    return None


def _project_rel_paths(root: Path) -> set[str]:
    root = Path(root).resolve()
    return {
        path.relative_to(root).as_posix()
        for path in root.rglob("*.py")
        if not any(part in _SKIP_DIRS for part in path.parts)
    }


_STDLIB_NAMES: dict[str, set[str] | None] = {}


def stdlib_module_names(module: str) -> set[str] | None:
    """Top-level names of a stdlib module, or ``None`` when not verifiable.

    Only the standard library is imported here: importing an arbitrary installed
    package could execute arbitrary code, so third-party names are deliberately
    left to the runtime instead of being guessed at.
    """
    root = module.split(".")[0]
    if root not in sys.stdlib_module_names or root == "__future__":
        return None
    if module in _STDLIB_NAMES:
        return _STDLIB_NAMES[module]
    try:
        imported = importlib.import_module(module)
        names: set[str] | None = set(dir(imported))
    except Exception:
        names = None
    _STDLIB_NAMES[module] = names
    return names


def check_local_import_names(text: str, source: Path, root: Path) -> list[str]:
    """Validate imports in a *new* file body before it is written.

    Covers, without importing the project or any third-party package:

    * local modules and packages (name must be defined there),
      including relative imports,
    * Django app modules (they are normal local packages),
    * the standard library (names are checked against the real module),
    * self-imports and module-level circular imports.

    Third-party names are not guessed at; a valid import is never rejected here.
    """
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    problems: list[str] = []
    local_import = False
    root_path = Path(root)
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        module = node.module or ""
        target = _resolve_import_file(root_path, source, module, node.level or 0)
        if target is None:
            # Not a local module: only the stdlib can be verified safely.
            if not node.level and module:
                available = stdlib_module_names(module)
                if available is not None:
                    for alias in node.names:
                        if alias.name != "*" and alias.name not in available:
                            problems.append(
                                f"imports `{alias.name}` from {module}, but the standard "
                                "library module does not define it"
                            )
            continue
        # ``from . import x`` legitimately pulls a submodule or attribute.
        if not module:
            continue
        local_import = True
        try:
            if target.resolve() == source.resolve():
                problems.append(f"imports from itself ({module}); this is a circular import")
                continue
            target_text = target.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        available = module_level_names(target_text)
        if available is None:
            continue
        for alias in node.names:
            if alias.name == "*" or alias.name in available:
                continue
            # ``from shop import models`` names a submodule, not an attribute.
            sibling = target.parent / alias.name
            if sibling.with_suffix(".py").is_file() or (sibling / "__init__.py").is_file():
                continue
            problems.append(
                f"imports `{alias.name}` from {module}, but that module does not define it"
            )

    if local_import:
        problems.extend(_cycle_problems(text, source, root_path))
    return problems


def _cycle_problems(text: str, source: Path, root: Path) -> list[str]:
    """Module-level import cycles that this file body would introduce."""
    try:
        rel = source.resolve().relative_to(root.resolve()).as_posix()
        known = _project_rel_paths(root)
        graph = build_top_level_graph(root)
    except (ValueError, OSError):
        return []
    problems: list[str] = []
    for target in top_level_local_imports(text, rel, known):
        if target == rel:
            continue  # already reported as a self-import
        if has_import_path(graph, target, rel):
            problems.append(
                f"top-level import of {target} would create a circular import "
                "(move it inside the function or import the module, not the name)"
            )
    return problems


# --------------------------------------------------------------- commands ----
def _python_files(paths: list[Path]) -> list[Path]:
    return [path for path in paths if path.suffix == ".py" and path.is_file()]


def _subprocess_env() -> dict[str, str]:
    """Environment for project commands: never trust stale project bytecode.

    A file rewritten twice within the same mtime tick (same size) can be served
    from a stale ``__pycache__`` and produce a false test verdict.  The cache is
    redirected outside the project instead of deleting the user's files.
    """
    cache = Path(tempfile.gettempdir()) / "devai-pycache"
    cache.mkdir(parents=True, exist_ok=True)
    return {
        **os.environ,
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPYCACHEPREFIX": str(cache),
    }


def _run(args: list[str], *, cwd: Path, timeout: float) -> tuple[int, str, str, bool]:
    try:
        completed = subprocess.run(
            args,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=_subprocess_env(),
        )
    except subprocess.TimeoutExpired:
        return -1, "", f"timed out after {timeout:.0f}s", True
    except OSError as exc:
        return -1, "", str(exc), False
    return completed.returncode, completed.stdout, completed.stderr, False


def ruff_path() -> str | None:
    candidate = Path(sys.executable).parent / "ruff"
    if candidate.is_file():
        return str(candidate)
    return shutil.which("ruff")


def type_checker() -> tuple[str, str] | None:
    """``(name, executable)`` for mypy/pyright when installed."""
    for name in ("mypy", "pyright"):
        candidate = Path(sys.executable).parent / name
        if candidate.is_file():
            return name, str(candidate)
        found = shutil.which(name)
        if found:
            return name, found
    return None


def detect_test_command(root: Path) -> list[str] | None:
    """Best local test command, or ``None`` when the project has no tests."""
    root = Path(root)
    if (root / "manage.py").is_file():
        return [sys.executable, "manage.py", "test", "--verbosity", "1"]
    has_pytest_config = any(
        (root / name).is_file() for name in ("pytest.ini", "tox.ini", "setup.cfg")
    )
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
            has_pytest_config = has_pytest_config or "pytest" in data.get("tool", {})
        except (OSError, tomllib.TOMLDecodeError):
            pass
    if has_pytest_config or (root / "tests").is_dir():
        return [sys.executable, "-m", "pytest", "-q"]
    if list(root.glob("test_*.py")) or list(root.glob("*_test.py")):
        return [sys.executable, "-m", "pytest", "-q"]
    return None


# ------------------------------------------------------------------ checks ----
def check_syntax(root: Path, paths: list[Path] | None = None) -> CheckResult:
    root = Path(root)
    targets = _python_files(paths) if paths is not None else _project_python(root)
    failures: list[str] = []
    for path in targets:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            failures.append(f"{path.relative_to(root)}: {exc}")
            continue
        ok, message = validate_syntax(text, str(path))
        if not ok:
            failures.append(f"{path.relative_to(root)}: {message}")
    if failures:
        return CheckResult("syntax", "fail", "\n".join(failures[:20]))
    return CheckResult("syntax", "pass", f"{len(targets)} python file(s) parse")


def _project_python(root: Path) -> list[Path]:
    found: list[Path] = []
    for path in root.rglob("*.py"):
        if any(part in _SKIP_DIRS for part in path.parts):
            continue
        found.append(path)
        if len(found) >= 2000:
            break
    return found


def check_ruff(root: Path, paths: list[Path] | None = None, *, timeout: float = 120) -> CheckResult:
    ruff = ruff_path()
    if ruff is None:
        return CheckResult("ruff", "unavailable", "ruff is not installed")
    targets = [str(path) for path in paths] if paths else [str(root)]
    code, stdout, stderr, timed_out = _run(
        [ruff, "check", "--no-cache", *targets], cwd=root, timeout=timeout
    )
    output = (stdout + stderr).strip()
    if timed_out:
        return CheckResult("ruff", "fail", output or "timed out")
    if code == 0:
        return CheckResult("ruff", "pass", "no lint findings")
    return CheckResult("ruff", "fail", output[:MAX_DETAIL])


def _resolves_below(path: Path, root: Path, module: str) -> bool:
    """Is ``module`` a package of a nested project (e.g. ``examples/``, fixtures)?

    Imports are resolved against the repository root, so a file inside a nested
    project (one with its own package root) looks like it imports a missing
    third-party module.  Walk up from the file to the root and accept the import
    when it points at a real local module.
    """
    parts = module.split(".")
    if not parts or not parts[0]:
        return False
    parent = path.parent.resolve()
    root = root.resolve()
    while True:
        base = parent.joinpath(*parts)
        if base.with_suffix(".py").is_file() or (base / "__init__.py").is_file():
            return True
        if parent == root or root not in parent.parents:
            return False
        parent = parent.parent


def check_imports(root: Path, paths: list[Path] | None = None) -> CheckResult:
    """Static import validation: local imports must point at real files."""
    root = Path(root)
    graph = build_import_graph(root)
    targets = _python_files(paths) if paths is not None else _project_python(root)
    unresolved: list[str] = []
    missing_packages: set[str] = set()
    for path in targets:
        rel = path.relative_to(root).as_posix()
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for module, _names in extract_python_imports(text):
            if not module or module.startswith("."):
                normalized = module.lstrip(".")
                if module and normalized:
                    candidate = (path.parent / Path(*normalized.split("."))).with_suffix(".py")
                    if (
                        not candidate.is_file()
                        and not (
                            path.parent / Path(*normalized.split(".")) / "__init__.py"
                        ).is_file()
                    ):
                        unresolved.append(f"{rel}: relative import {module}")
                continue
            top = module.split(".")[0]
            if top in sys.stdlib_module_names or top == "devai":
                continue
            if module in graph.external.get(rel, set()) or top in graph.external.get(rel, set()):
                if _resolves_below(path, root, module) or _resolves_below(path, root, top):
                    continue  # module of a nested project, not a missing dependency
                if _installed(top) is False:
                    missing_packages.add(top)
    if unresolved:
        return CheckResult("imports", "fail", "\n".join(unresolved[:20]))
    if missing_packages:
        return CheckResult(
            "imports",
            "fail",
            "modules not installed: " + ", ".join(sorted(missing_packages)[:20]),
        )
    return CheckResult("imports", "pass", f"{len(targets)} file(s): all imports resolve")


_SPEC_CACHE: dict[str, bool | None] = {}


def _installed(module: str) -> bool | None:
    if module in _SPEC_CACHE:
        return _SPEC_CACHE[module]
    try:
        result = importlib.util.find_spec(module) is not None
    except (ImportError, ValueError, ModuleNotFoundError):
        result = None
    _SPEC_CACHE[module] = result
    return result


def check_types(
    root: Path, paths: list[Path] | None = None, *, timeout: float = 180
) -> CheckResult:
    tool = type_checker()
    if tool is None:
        return CheckResult("types", "unavailable", "mypy/pyright is not installed")
    name, executable = tool
    targets = [str(path.relative_to(root)) for path in paths] if paths else ["."]
    args = [executable, *targets] if name == "mypy" else [executable, "--outputjson", *targets]
    code, stdout, stderr, timed_out = _run(args, cwd=root, timeout=timeout)
    output = (stdout + stderr).strip()
    if timed_out:
        return CheckResult("types", "fail", f"{name} timed out")
    if code == 0:
        return CheckResult("types", "pass", f"{name}: no type errors")
    if name == "pyright":
        try:
            payload = json.loads(stdout)
            errors = payload.get("summary", {}).get("errorCount", "?")
            return CheckResult("types", "fail", f"pyright: {errors} error(s)")
        except (ValueError, TypeError):
            pass
    return CheckResult("types", "fail", output[:MAX_DETAIL])


def check_django(root: Path, *, timeout: float = 120) -> CheckResult:
    manage = Path(root) / "manage.py"
    if not manage.is_file():
        return CheckResult("django", "skipped", "no manage.py")
    code, stdout, stderr, timed_out = _run(
        [sys.executable, "manage.py", "check"], cwd=Path(root), timeout=timeout
    )
    output = (stdout + stderr).strip()
    if timed_out:
        return CheckResult("django", "fail", "manage.py check timed out")
    if code == 0:
        first = output.splitlines()[0] if output else "system check ok"
        return CheckResult("django", "pass", first)
    return CheckResult("django", "fail", output[:MAX_DETAIL])


def run_tests(root: Path, command: list[str] | None = None, *, timeout: float = 300) -> CheckResult:
    """Run the project's tests and summarise pass/fail counts."""
    root = Path(root)
    command = command or detect_test_command(root)
    if command is None:
        return CheckResult("tests", "skipped", "no test command detected")
    code, stdout, stderr, timed_out = _run(command, cwd=root, timeout=timeout)
    output = (stdout + "\n" + stderr).strip()
    counts = parse_pytest_summary(output)
    if timed_out:
        return CheckResult("tests", "fail", "tests timed out\n" + _tail(output))
    if code == 0:
        passed = counts.get("passed", 0)
        return CheckResult("tests", "pass", f"{passed or 'all'} passed\n{_tail(output)}")
    detail = (
        f"{counts.get('passed', 0)} passed, {counts.get('failed', 0)} failed, "
        f"{counts.get('errors', 0)} errors (exit {code})\n{_tail(output)}"
    )
    return CheckResult("tests", "fail", detail)


def _tail(text: str, lines: int = 40) -> str:
    return "\n".join(text.splitlines()[-lines:])


def _existing(root: Path, files: list[str] | None) -> list[Path] | None:
    if not files:
        return None
    found: list[Path] = []
    for raw in files:
        candidate = Path(raw)
        candidate = candidate if candidate.is_absolute() else Path(root) / candidate
        if candidate.is_file():
            found.append(candidate)
    return found or None


def run_quality(
    root: Path | str,
    *,
    files: list[str] | None = None,
    include_tests: bool = False,
    include_django: bool = True,
    timeout: float = 300,
    gate: object | None = None,
) -> QualityReport:
    """Run the static checks, then optionally Django checks and tests.

    ``gate`` is a callable ``(action, command) -> None`` that raises when the
    operation is not approved; it is never bypassed.
    """
    root = Path(root).resolve()
    report = QualityReport(root=str(root))
    paths = _existing(root, files)

    report.checks.append(check_syntax(root, paths))
    report.checks.append(check_ruff(root, paths))
    report.checks.append(check_imports(root, paths))
    report.checks.append(check_types(root, paths))

    # Only report Django when the project actually has a manage.py; a skipped
    # entry on every non-Django project is noise.
    if include_django and (root / "manage.py").is_file():
        if gate is not None:
            gate("django check", "manage.py check")
        report.checks.append(check_django(root, timeout=min(timeout, 120)))

    if include_tests:
        if gate is not None:
            gate("run tests", " ".join(detect_test_command(root) or ["<none>"]))
        report.checks.append(run_tests(root, timeout=timeout))
    return report


def failing_summary(report: QualityReport, *, max_chars: int = 2500) -> str:
    """Compact failure text suitable for feeding back to the model."""
    lines = []
    for check in report.failed:
        lines.append(f"### {check.name}")
        lines.extend(check.detail.splitlines()[:25])
    text = "\n".join(lines)
    return text[:max_chars] if text else "no failures"


def failure_signature(output: str) -> str:
    """Stable key for a failure so retries are not repeated blindly."""
    cleaned = re.sub(r"\d+\.\d+s", "<t>", output)
    cleaned = re.sub(r"0x[0-9a-f]+", "<addr>", cleaned)
    return cleaned.strip()[:2000]
