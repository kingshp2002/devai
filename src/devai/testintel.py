"""Where should a new test go, and how should it be run?

A coding agent that appends a pytest function to a Django ``TestCase`` file (or
vice versa) produces a test that never runs.  This module picks the test file
from the project's *existing* conventions, so a generated test lands where the
runner will actually collect it, and it never asks the model to choose a path.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

_SKIP_DIRS = {".venv", "venv", "node_modules", "__pycache__", ".git", ".mypy_cache"}
_MODULE = re.compile(r"^[A-Za-z_][\w]*$")


@dataclass(slots=True)
class TestTarget:
    """The one file a new test belongs in, plus how to run just that file."""

    path: str
    exists: bool
    runner: str  # "django" | "pytest"
    label: str
    reason: str
    related: list[str] = field(default_factory=list)

    def command(self) -> list[str]:
        if self.runner == "django" and self.label:
            return [sys.executable, "manage.py", "test", self.label, "--verbosity", "1"]
        return [sys.executable, "-m", "pytest", "-q", self.path]

    def describe(self) -> str:
        state = "existing" if self.exists else "new file"
        return f"{self.path} ({state}, {self.runner}: {self.label}) — {self.reason}"

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "exists": self.exists,
            "runner": self.runner,
            "label": self.label,
            "reason": self.reason,
        }


def _python_files(root: Path, *, limit: int = 600) -> list[str]:
    found: list[str] = []
    for path in root.rglob("*.py"):
        if any(part in _SKIP_DIRS for part in path.parts):
            continue
        found.append(path.relative_to(root).as_posix())
        if len(found) >= limit:
            break
    return found


def is_test_file(rel: str) -> bool:
    """Does this project-relative path look like a test module?"""
    name = Path(rel).name
    return (
        name.startswith("test_")
        or name.endswith("_test.py")
        or name in {"tests.py", "conftest.py"}
        or "/tests/" in f"/{rel}"
    )


def _module_package(module_rel: str) -> tuple[str, str]:
    """``shop/models.py`` -> (``shop``, ``models``)."""
    path = Path(module_rel)
    stem = path.stem
    parts = path.parts[:-1]
    if stem == "__init__" and parts:
        return "/".join(parts[:-1]), parts[-1]
    return "/".join(parts), stem


def _dotted(rel: str) -> str:
    return rel[: -len(".py")].replace("/", ".") if rel.endswith(".py") else rel


def related_test_files(root: Path | str, module_rel: str) -> list[str]:
    """Test files that already mention this module, by path convention."""
    root = Path(root)
    app_path, stem = _module_package(module_rel)
    candidates = [
        f"{app_path}/tests/test_{stem}.py",
        f"{app_path}/tests_{stem}.py",
        f"{app_path}/tests.py",
        f"tests/{app_path}/test_{stem}.py",
        f"tests/test_{stem}.py",
    ]
    found = [rel for rel in candidates if (root / rel).is_file()]
    # Also count any test file that imports the module.
    needle = f"{stem}" if app_path else stem
    for rel in _python_files(root):
        if rel in found or not is_test_file(rel):
            continue
        try:
            text = (root / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if re.search(rf"\b(import|from)\b[^\n]*\b{re.escape(needle)}\b", text):
            found.append(rel)
    return found


def choose_test_target(root: Path | str, module_rel: str) -> TestTarget:
    """Pick the single test file a new test for ``module_rel`` belongs in."""
    root = Path(root)
    app_path, stem = _module_package(module_rel)
    related = related_test_files(root, module_rel)
    if related:
        existing = related[0]
        return TestTarget(
            path=existing,
            exists=True,
            runner=_runner(root, existing),
            label=_label(existing),
            reason=f"test file already used for {stem}",
            related=related,
        )

    files = _python_files(root)
    has_app_tests_package = any(
        rel.startswith(f"{app_path}/tests/") for rel in files if app_path
    )
    has_root_tests_dir = any(rel.startswith("tests/") for rel in files)
    app_tests_file = f"{app_path}/tests.py"

    if app_path and has_app_tests_package:
        path, reason = f"{app_path}/tests/test_{stem}.py", "follows app/tests/test_*.py"
    elif app_path and (root / app_tests_file).is_file():
        path, reason = app_tests_file, "Django's default app/tests.py"
    elif has_root_tests_dir:
        path, reason = f"tests/test_{stem}.py", "follows the tests/ directory"
    elif app_path:
        path, reason = app_tests_file, "no tests yet; Django's default app/tests.py"
    else:
        path, reason = f"tests/test_{stem}.py", "no tests yet; pytest default"
    return TestTarget(
        path=path,
        exists=(root / path).is_file(),
        runner=_runner(root, path),
        label=_label(path),
        reason=reason,
    )


def _runner(root: Path, test_rel: str) -> str:
    if (root / "manage.py").is_file() and not test_rel.startswith("tests/"):
        return "django"
    return "pytest"


def _label(test_rel: str) -> str:
    """A Django test label (``shop.tests``) or the pytest path."""
    if not test_rel.endswith(".py"):
        return ""
    if test_rel.endswith("/tests.py"):
        package = test_rel[: -len("tests.py")].rstrip("/")
        return f"{package.replace('/', '.')}.tests" if package else "tests"
    if "/tests/" in f"/{test_rel}":
        parts = test_rel[: -len(".py")].split("/")
        index = parts.index("tests")
        package_parts = parts[:index]
        test_parts = parts[index + 1 :]
        if package_parts and test_parts:
            return ".".join([*package_parts, "tests", *test_parts])
    return test_rel


def test_write_directive(
    target: TestTarget, *, existing_content: str = "", line_count: int | None = None
) -> str:
    """Prompt text that pins the model to one test file and its conventions."""
    lines = [
        f"Write the new test(s) ONLY in `{target.path}`.",
        "Do not modify any other file.",
    ]
    if target.exists:
        lines.append(
            "Append to the existing file and follow its existing style "
            f"({'Django TestCase' if target.runner == 'django' else 'pytest functions'})."
        )
        last = line_count or len(existing_content.splitlines())
        if last > 0:
            lines.append(
                f"The file has {last} lines. To append, use replace_lines with "
                f"start_line={last + 1} and end_line={last + 1} and put ONLY the new "
                "test in `new` (do not repeat any existing line)."
            )
    else:
        lines.append("The file does not exist yet; create it with a `write` edit.")
    if existing_content.strip():
        lines.append(
            "Existing tests in that file (match the imports and class names exactly):\n"
            + existing_content
        )
    return "\n".join(lines)


def targeted_test_command(root: Path | str, target: TestTarget) -> list[str] | None:
    """Command that runs only the target test file, or ``None`` when unsafe."""
    if target.runner == "django" and not _MODULE.match(target.label.split(".")[0]):
        return None
    if target.runner == "django" and not (Path(root) / "manage.py").is_file():
        return None
    return target.command()
