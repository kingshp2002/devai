"""Deterministic target-file selection for edit plans.

The retrieval step tells the model *where to look*; this module decides *where
it may write*.  A 0.5B model routinely edits the file it just read instead of
the file the task names (it rewrote ``models.py`` when asked for a serializer and
``tests/test_manage.py`` when told to use ``tests.py``).  Prompting alone does
not fix that, so the decision is made here, from the task text, the symbol
definitions and the project's test conventions, and the plan is validated
against it before a byte is written.

Resolution order:

1. a test-writing task is pinned to the test file chosen by
   :mod:`devai.testintel` (never the model's choice),
2. files the task names explicitly (``shop/urls.py``) are targets; a named file
   that does not exist is a *new* file only when the task also asks to create it,
3. otherwise the files that define the identifiers the task mentions
   (``apply_discount`` → ``shop/services.py``); test modules are excluded unless
   the task names them, so "fix the production code" cannot edit a test.

When nothing can be resolved confidently the decision is not enforced: the goal
is to reject unrelated edits, never to reject a valid one.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path

from devai.testintel import TestTarget, is_test_file, related_test_files

_FILE_MENTION = re.compile(r"[\w./-]+\.(?:py|js|ts|tsx|jsx|html|toml|json|md|ya?ml)")
#: Commands in the task text name tools, not edit targets (``python manage.py test``).
_COMMAND_SPAN = re.compile(r"`[^`]*\b(?:python3?|pytest|ruff|mypy|django-admin)\b[^`]*`")
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{3,}")
_CREATE_HINT = re.compile(
    r"\b(create|add|new|generate|introduce)\b", re.IGNORECASE
)
_SKIP_DIRS = {".venv", "venv", "node_modules", "__pycache__", ".git", ".mypy_cache"}
#: Words that look like identifiers but never name project code.
_CAMEL = re.compile(r"\b[A-Z][A-Za-z0-9]{2,}\b")
#: Framework/base names a new module imports but does not define itself.
_NOT_DEFINED = {
    "API",
    "Add",
    "Create",
    "Delete",
    "Expose",
    "Fix",
    "Get",
    "Keep",
    "New",
    "Return",
    "Run",
    "Test",
    "Tests",
    "Update",
    "Write",
    "APIView",
    "Decimal",
    "Django",
    "GET",
    "HttpResponse",
    "JSON",
    "JsonResponse",
    "ModelSerializer",
    "POST",
    "Serializer",
    "TestCase",
    "URL",
}
_STOP = {
    "able",
    "about",
    "after",
    "also",
    "and",
    "check",
    "code",
    "create",
    "does",
    "equal",
    "equals",
    "existing",
    "file",
    "files",
    "find",
    "from",
    "have",
    "into",
    "json",
    "keep",
    "list",
    "make",
    "model",
    "must",
    "name",
    "need",
    "only",
    "pass",
    "passing",
    "price",
    "product",
    "response",
    "return",
    "should",
    "that",
    "them",
    "test",
    "tests",
    "than",
    "the",
    "this",
    "true",
    "using",
    "value",
    "when",
    "which",
    "with",
    "write",
}


@dataclass(slots=True)
class TargetDecision:
    """The files a plan may change, and why."""

    files: list[str] = field(default_factory=list)
    new_files: list[str] = field(default_factory=list)
    primary: str = ""
    reasons: list[str] = field(default_factory=list)
    #: ``False`` means "could not resolve confidently" — validation is advisory.
    confident: bool = False
    #: Symbols a newly created file must define (taken from the task text).
    required: list[str] = field(default_factory=list)

    def allows(self, path: str) -> bool:
        return path in self.files or path in self.new_files

    def allowed_text(self) -> str:
        return ", ".join([*self.files, *self.new_files]) or "(none)"

    def describe(self) -> str:
        lines = [f"target files: {self.allowed_text()}"]
        lines += [f"  {reason}" for reason in self.reasons]
        return "\n".join(lines)

    def as_prompt(self) -> str:
        """Prompt block pinning the model to these paths."""
        allowed = self.allowed_text()
        lines = [
            "Target files resolved from the task (deterministic, not your choice):",
            f"{allowed}",
            "Only those paths may appear in `edits`.",
        ]
        if self.new_files:
            lines.append(
                "New file(s) that must be created with action `write`: "
                + ", ".join(self.new_files)
            )
        lines.append("Every other path will be rejected.")
        return "\n".join(lines)

    def to_dict(self) -> dict[str, object]:
        return {
            "files": self.files,
            "new_files": self.new_files,
            "primary": self.primary,
            "confident": self.confident,
            "reasons": self.reasons,
            "required": self.required,
        }


def _defined_names(text: str) -> set[str]:
    """Functions, classes (any depth) and module assignments; never imports.

    Imports are excluded on purpose: a file that does ``from shop.models import
    Product`` does not *own* ``Product``, so it must not become a target.
    """
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return set()
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            names.add(node.name)
    for node in tree.body:
        if isinstance(node, ast.Assign):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def _owners(root: Path, identifiers: set[str], *, limit: int = 400) -> list[str]:
    """Project files that define one of ``identifiers``, most matches first."""
    scored: list[tuple[int, str]] = []
    scanned = 0
    for path in root.rglob("*.py"):
        if any(part in _SKIP_DIRS for part in path.parts):
            continue
        scanned += 1
        if scanned > limit:
            break
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        matches = identifiers & _defined_names(text)
        if not matches:
            continue
        rel = path.relative_to(root).as_posix()
        scored.append((len(matches), rel))
    scored.sort(key=lambda item: (-item[0], len(item[1]), item[1]))
    return [rel for _score, rel in scored]


def _production_files_for_tests(
    root: Path, test_files: list[str], identifiers: set[str]
) -> list[str]:
    """Production modules called by the test classes the task names.

    A bug-fix task usually names its failing test (``shop.tests.DiscountTests``)
    and not the broken function.  Walking the calls inside that class maps the
    test back to the module that must change (``apply_discount`` →
    ``shop/services.py``) without guessing from the model's output.
    """
    found: list[str] = []
    for rel in test_files:
        try:
            tree = ast.parse((root / rel).read_text(encoding="utf-8", errors="replace"))
        except (OSError, SyntaxError):
            continue
        called: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and node.name in identifiers:
                for inner in ast.walk(node):
                    if not isinstance(inner, ast.Call):
                        continue
                    func = inner.func
                    if isinstance(func, ast.Name):
                        called.add(func.id)
                    elif isinstance(func, ast.Attribute):
                        called.add(func.attr)
        if not called:
            continue
        for owner in _owners(root, called):
            if not is_test_file(owner) and owner not in found:
                found.append(owner)
    return found


def resolve_targets(
    root: Path | str,
    *,
    task: str,
    plan: str = "",
    retrieved: list[str] | tuple[str, ...] = (),
    test_target: TestTarget | None = None,
    writing_tests: bool = False,
) -> TargetDecision:
    """Decide which paths an edit plan for ``task`` may touch."""
    root = Path(root)
    # File mentions skip commands (they name the runner, not a file to edit);
    # identifiers keep them so a named test class (DiscountTests) still counts.
    original = f"{task}\n{plan}"
    text = _COMMAND_SPAN.sub(" ", original)

    if writing_tests and test_target is not None:
        exists = (root / test_target.path).is_file()
        decision = TargetDecision(
            files=[] if not exists else [test_target.path],
            new_files=[] if exists else [test_target.path],
            primary=test_target.path,
            confident=True,
            reasons=[
                f"test file chosen from the project's conventions: {test_target.reason}"
            ],
        )
        return decision

    named: list[str] = []
    candidates_new: list[str] = []
    for raw in _FILE_MENTION.findall(text):
        rel = raw.lstrip("./")
        if rel in named or rel in candidates_new:
            continue
        path = root / rel
        if path.is_file():
            named.append(rel)
        elif path.suffix == ".py" and path.parent.is_dir():
            candidates_new.append(rel)

    identifiers = {
        token for token in _IDENTIFIER.findall(original) if token.lower() not in _STOP
    }
    owners = _owners(root, identifiers) if identifiers else []
    from_tests = _production_files_for_tests(
        root, [rel for rel in owners if is_test_file(rel)], identifiers
    )

    pooled = list(dict.fromkeys([*from_tests, *named, *owners]))
    # A task that says "fix the production code" must not edit the test module,
    # but a task that names the test file explicitly may.
    files = [rel for rel in pooled if rel in named or not is_test_file(rel)]

    creates_allowed = bool(_CREATE_HINT.search(task))
    new_files = [rel for rel in candidates_new if creates_allowed] if creates_allowed else []

    reasons: list[str] = []
    if from_tests:
        reasons.append(
            "called by the test the task names: " + ", ".join(from_tests)
        )
    if named:
        reasons.append("named in the task: " + ", ".join(named))
    owned = [rel for rel in owners[:3] if rel not in named]
    if owned:
        reasons.append("defines a symbol the task mentions: " + ", ".join(owned))
    for rel in candidates_new:
        if rel in new_files:
            reasons.append(f"{rel} does not exist and the task asks to create it")
        else:
            reasons.append(
                f"{rel} does not exist and the task does not ask for a new file"
            )

    primary = (files or new_files or [""])[0]
    for rel in files:
        related = related_test_files(root, rel)
        if related:
            reasons.append(f"related tests for {rel}: " + ", ".join(related[:3]))

    required = [
        token
        for token in dict.fromkeys(_CAMEL.findall(original))
        if token not in _NOT_DEFINED
    ]
    return TargetDecision(
        files=files,
        new_files=new_files,
        primary=primary,
        reasons=reasons,
        confident=bool(files or new_files),
        required=required if new_files else [],
    )


def reject_reason(decision: TargetDecision, path: str, *, exists: bool) -> str:
    """Human-readable reason a path violates the decision ('' when allowed)."""
    if not decision.confident or decision.allows(path):
        return ""
    allowed = decision.allowed_text()
    if not exists:
        return (
            f"is unrelated to this task; only {allowed} may change, and no new file "
            "is justified by the task"
        )
    return (
        f"is unrelated to this task; only {allowed} may change (chosen because: "
        f"{decision.reasons[0] if decision.reasons else 'task text'})"
    )
