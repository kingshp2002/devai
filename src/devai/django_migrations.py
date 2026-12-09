"""Django migration intelligence.

The workflow never edits migration files itself and never applies them.  It can:

1. ask Django whether migrations are missing (``makemigrations --check``, read-only),
2. show what Django *would* generate (``--dry-run --verbosity 3``),
3. after explicit approval, let Django create the files,
4. inspect the generated operations/dependencies with the AST,
5. re-check that the project is consistent.

``migrate`` is not implemented on purpose: applying schema changes to a database
is a deployment decision, not something a coding agent may do.  Every command
goes through the project's own ``manage.py`` and therefore the same settings the
developer uses; nothing is executed against a remote database.
"""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

from devai.project.django import DjangoProfile

#: The only manage.py subcommands this module may ever run.
ALLOWED_COMMANDS = frozenset({"makemigrations", "check"})
_APP_IN_OUTPUT = re.compile(r"Migrations for '([^']+)'")
MANAGE_TIMEOUT = 300


class MigrationError(RuntimeError):
    """A migration command failed or was not allowed."""


@dataclass(slots=True)
class MigrationStatus:
    status: str  # clean | pending | unavailable | error
    detail: str = ""
    apps: list[str] = field(default_factory=list)

    @property
    def pending(self) -> bool:
        return self.status == "pending"


@dataclass(slots=True)
class MigrationOperation:
    kind: str
    model: str = ""
    name: str = ""
    field_type: str = ""
    detail: str = ""


@dataclass(slots=True)
class MigrationFile:
    path: str
    app: str = ""
    dependencies: list[list[str]] = field(default_factory=list)
    operations: list[MigrationOperation] = field(default_factory=list)
    initial: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "app": self.app,
            "dependencies": self.dependencies,
            "initial": self.initial,
            "operations": [asdict(operation) for operation in self.operations],
        }

    def describe(self) -> str:
        ops = ", ".join(operation.kind for operation in self.operations) or "no operations"
        return f"{self.path}: {ops}"


@dataclass(slots=True)
class MigrationReport:
    check: MigrationStatus
    proposal: str = ""
    created: list[str] = field(default_factory=list)
    inspected: list[MigrationFile] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.check.status == "clean" and not self.problems

    def to_dict(self) -> dict[str, object]:
        return {
            "check": asdict(self.check),
            "proposal": self.proposal,
            "created": self.created,
            "inspected": [item.to_dict() for item in self.inspected],
            "problems": self.problems,
        }


def apps_from_output(text: str) -> list[str]:
    """App labels named in ``makemigrations --check`` output (``for 'shop'``)."""
    found: list[str] = []
    for match in _APP_IN_OUTPUT.finditer(text):
        if match.group(1) not in found:
            found.append(match.group(1))
    return found


def _manage(root: Path, *args: str, timeout: float = MANAGE_TIMEOUT) -> tuple[int, str]:
    """Run a whitelisted ``manage.py`` command; never shell, never ``migrate``."""
    if not args or args[0] not in ALLOWED_COMMANDS:
        raise MigrationError(f"refusing to run manage.py {args[0] if args else '<none>'}")
    if not (root / "manage.py").is_file():
        raise MigrationError("no manage.py in this project")
    try:
        completed = subprocess.run(
            [sys.executable, "manage.py", *args],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise MigrationError(str(exc)) from exc
    output = (completed.stdout + "\n" + completed.stderr).strip()
    return completed.returncode, output


def check_migrations(
    root: Path | str, *, apps: list[str] | None = None, timeout: float = MANAGE_TIMEOUT
) -> MigrationStatus:
    """Are migrations missing?  Read-only (``--check --dry-run``)."""
    root = Path(root)
    if not (root / "manage.py").is_file():
        return MigrationStatus("unavailable", "no manage.py")
    try:
        code, output = _manage(
            root, "makemigrations", "--check", "--dry-run", *(apps or []), timeout=timeout
        )
    except MigrationError as exc:
        return MigrationStatus("error", str(exc))
    if code == 0:
        return MigrationStatus("clean", output or "no model changes pending")
    if code == 1:
        return MigrationStatus("pending", output[-3000:], apps=list(apps or []))
    return MigrationStatus("error", output[-3000:] or f"exit {code}")


def propose_migrations(
    root: Path | str, *, apps: list[str] | None = None, timeout: float = MANAGE_TIMEOUT
) -> str:
    """What Django would write, without writing it (``--dry-run --verbosity 3``)."""
    code, output = _manage(
        Path(root),
        "makemigrations",
        "--dry-run",
        "--verbosity",
        "3",
        *(apps or []),
        timeout=timeout,
    )
    if code != 0:
        raise MigrationError(output[-3000:] or f"exit {code}")
    return output


def create_migrations(
    root: Path | str,
    *,
    apps: list[str] | None = None,
    profile: DjangoProfile | None = None,
    timeout: float = MANAGE_TIMEOUT,
) -> tuple[list[str], str]:
    """Let Django create the migration files; return (created paths, output)."""
    root = Path(root)
    before = _migration_files(root, profile)
    code, output = _manage(
        root, "makemigrations", "--noinput", *(apps or []), timeout=timeout
    )
    after = _migration_files(root, profile)
    created = sorted(after - before)
    if code != 0 and not created:
        raise MigrationError(output[-3000:] or f"makemigrations exited {code}")
    return created, output


def _migration_files(root: Path, profile: DjangoProfile | None) -> set[str]:
    if profile is not None:
        directories = [root / rel for rel in profile.migration_dirs]
    else:
        directories = list(root.glob("*/migrations"))
    found: set[str] = set()
    for directory in directories:
        if not directory.is_dir():
            continue
        for path in directory.glob("*.py"):
            if path.name == "__init__.py":
                continue
            found.add(path.relative_to(root).as_posix())
    return found


def inspect_migration(path: Path, *, root: Path | None = None) -> MigrationFile:
    """Read a migration file's dependencies and operations with the AST."""
    text = path.read_text(encoding="utf-8", errors="replace")
    rel = path.relative_to(root).as_posix() if root is not None else path.name
    record = MigrationFile(path=rel, app=path.parent.parent.name)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return record
    for node in tree.body:
        if isinstance(node, ast.Assign):
            _read_migration_assignment(record, node)
        if isinstance(node, ast.ClassDef) and node.name == "Migration":
            for body_node in node.body:
                if isinstance(body_node, ast.Assign):
                    _read_migration_assignment(record, body_node)
    return record


def _read_migration_assignment(record: MigrationFile, node: ast.Assign) -> None:
    """Read ``dependencies``/``initial``/``operations`` at module or class level."""
    if not node.targets or not isinstance(node.targets[0], ast.Name):
        return
    name = node.targets[0].id
    if name == "dependencies":
        try:
            value = ast.literal_eval(node.value)
        except (ValueError, SyntaxError):
            return
        if isinstance(value, list):
            record.dependencies = [
                [str(part) for part in item]
                for item in value
                if isinstance(item, (list, tuple))
            ]
    elif name == "initial":
        record.initial = bool(getattr(node.value, "value", False))
    elif name == "operations":
        for call in _operation_calls(node.value):
            record.operations.append(_operation(call))


def _operation_calls(node: ast.AST) -> list[ast.Call]:
    if isinstance(node, (ast.List, ast.Tuple)):
        return [item for item in node.elts if isinstance(item, ast.Call)]
    return []


def _operation(call: ast.Call) -> MigrationOperation:
    if isinstance(call.func, ast.Name):
        kind = call.func.id
    elif isinstance(call.func, ast.Attribute):
        kind = call.func.attr
    else:
        kind = ""
    operation = MigrationOperation(kind=kind)
    for keyword in call.keywords:
        if keyword.arg == "model_name" and isinstance(keyword.value, ast.Constant):
            operation.model = str(keyword.value.value)
        elif keyword.arg == "name" and isinstance(keyword.value, ast.Constant):
            operation.name = str(keyword.value.value)
        elif keyword.arg == "field" and isinstance(keyword.value, ast.Call):
            inner = keyword.value.func
            operation.field_type = inner.id if isinstance(inner, ast.Name) else ""
    return operation


def validate_migrations(
    root: Path | str,
    created: list[str],
    *,
    profile: DjangoProfile | None = None,
    timeout: float = MANAGE_TIMEOUT,
) -> tuple[bool, list[str], list[MigrationFile]]:
    """Check dependencies, generated operations and project consistency.

    Returns ``(ok, problems, inspected_files)``.  Never applies the migrations.
    """
    root = Path(root)
    problems: list[str] = []
    inspected: list[MigrationFile] = []
    known: set[tuple[str, str]] = set()
    if profile is not None:
        for app in profile.apps:
            for name in app.migrations:
                known.add((app.name, name[: -len(".py")]))
    for rel in created:
        path = root / rel
        if not path.is_file():
            problems.append(f"{rel}: file was not created")
            continue
        record = inspect_migration(path, root=root)
        inspected.append(record)
        if not record.operations:
            problems.append(f"{rel}: migration has no operations")
        for dependency in record.dependencies:
            if len(dependency) != 2:
                problems.append(f"{rel}: malformed dependency {dependency}")
                continue
            app, name = dependency[0], dependency[1]
            if app == "__first__":
                continue
            if (app, name) in known:
                continue
            target = root / app.replace(".", "/") / "migrations" / f"{name}.py"
            if not target.is_file():
                problems.append(f"{rel}: dependency {app}.{name} does not exist")
    check = check_migrations(root, timeout=timeout)
    if check.status != "clean":
        problems.append("migrations are still pending after creation: " + check.detail[:500])
    try:
        code, output = _manage(root, "check", timeout=min(timeout, 120))
    except MigrationError as exc:
        problems.append(f"manage.py check failed: {exc}")
        return False, problems, inspected
    if code != 0:
        problems.append("manage.py check: " + output[-800:])
    return (not problems), problems, inspected


def run_model_migrations(
    root: Path | str,
    *,
    apps: list[str],
    profile: DjangoProfile | None = None,
    approve_write: object | None = None,
    printer: object | None = None,
) -> MigrationReport:
    """The end-to-end model-change workflow (check → propose → create → validate).

    ``approve_check``/``approve_write`` are ``callable(detail) -> None`` that raise
    when the operation is not approved.  Nothing is created without them.
    """
    root = Path(root)
    report = MigrationReport(check=check_migrations(root, apps=apps))
    if report.check.status != "pending":
        return report

    try:
        report.proposal = propose_migrations(root, apps=apps)
    except MigrationError as exc:
        report.problems.append(f"cannot propose migrations: {exc}")
        return report
    if callable(printer):
        printer("Proposed migration:\n" + report.proposal)
    if approve_write is None:
        report.problems.append("migration creation was not approved")
        return report
    approve_write(report.proposal)

    try:
        created, _output = create_migrations(root, apps=apps, profile=profile)
    except MigrationError as exc:
        report.problems.append(f"makemigrations failed: {exc}")
        return report
    report.created = created
    if not created:
        report.problems.append("Django reported a pending change but wrote no migration")
        return report

    ok, problems, inspected = validate_migrations(root, created, profile=profile)
    report.inspected = inspected
    report.problems.extend(problems)
    report.check = check_migrations(root, apps=apps)
    if report.check.status == "error":
        report.problems.append(report.check.detail[:500])
    assert ok or report.problems
    return report


def test_database_is_safe(profile: DjangoProfile) -> tuple[bool, str]:
    """Refuse to run Django tests against what looks like a real database.

    Django's own runner always creates a temporary ``test_*`` database, so the
    only additional guard needed is that a non-SQLite backend points at the local
    machine instead of a shared server.
    """
    if not profile.databases:
        return True, "no database configured"
    for alias, engine in profile.databases.items():
        if not engine:
            continue
        if engine.endswith("sqlite3"):
            continue
        return False, (
            f"database '{alias}' uses {engine}; refusing to run anything because "
            "the test database target is not verifiable as local"
        )
    return True, "sqlite databases: Django creates a temporary test database"
