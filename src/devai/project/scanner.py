"""Project intelligence: what kind of codebase is this?

The scanner is read-only and cheap: it walks the tree once (respecting
``.gitignore``), counts languages, finds build/config files, extracts declared
dependencies and detects frameworks.  The agent uses this profile to decide
which files are worth reading before it writes anything.
"""

from __future__ import annotations

import json
import subprocess
import tomllib
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

from devai.project.ignore import IgnoreRules, decode_utf8, has_control_chars, is_binary_path

LANGUAGE_BY_SUFFIX: dict[str, str] = {
    ".py": "Python",
    ".pyi": "Python",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".mjs": "JavaScript",
    ".cjs": "JavaScript",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".go": "Go",
    ".rs": "Rust",
    ".java": "Java",
    ".kt": "Kotlin",
    ".rb": "Ruby",
    ".php": "PHP",
    ".cs": "C#",
    ".c": "C",
    ".h": "C",
    ".cpp": "C++",
    ".hpp": "C++",
    ".html": "HTML",
    ".css": "CSS",
    ".scss": "SCSS",
    ".sql": "SQL",
    ".sh": "Shell",
    ".md": "Markdown",
    ".toml": "TOML",
    ".yaml": "YAML",
    ".yml": "YAML",
    ".json": "JSON",
}

IMPORTANT_FILES = (
    "pyproject.toml",
    "setup.py",
    "setup.cfg",
    "requirements.txt",
    "requirements-dev.txt",
    "Pipfile",
    "poetry.lock",
    "package.json",
    "tsconfig.json",
    "vite.config.ts",
    "next.config.js",
    "next.config.mjs",
    "manage.py",
    "Dockerfile",
    "docker-compose.yml",
    "Makefile",
    "README.md",
    "AGENTS.md",
    ".env.example",
    "pytest.ini",
    "ruff.toml",
    "alembic.ini",
)

MAX_SCAN_FILES = 4000
MAX_LINE_COUNT_BYTES = 400_000


@dataclass(slots=True)
class ProjectProfile:
    """A compact, serialisable description of a codebase."""

    root: str
    name: str
    languages: dict[str, int] = field(default_factory=dict)
    frameworks: list[str] = field(default_factory=list)
    important_files: list[str] = field(default_factory=list)
    dependencies: dict[str, list[str]] = field(default_factory=dict)
    entry_points: list[str] = field(default_factory=list)
    test_files: list[str] = field(default_factory=list)
    stats: dict[str, int] = field(default_factory=dict)
    git: dict[str, str] = field(default_factory=dict)
    tree: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

    @property
    def primary_language(self) -> str:
        return next(iter(self.languages), "unknown")

    def summary_line(self) -> str:
        langs = ", ".join(f"{name} ({count})" for name, count in list(self.languages.items())[:3])
        return (
            f"{self.name}: {self.stats.get('files', 0)} files, {langs or 'no code'} | "
            f"frameworks: {', '.join(self.frameworks) or 'none'}"
        )


def detect_language(path: Path) -> str:
    return LANGUAGE_BY_SUFFIX.get(path.suffix.lower(), "Other")


def iter_project_files(
    root: Path,
    *,
    ignore: IgnoreRules | None = None,
    max_files: int = MAX_SCAN_FILES,
    max_file_kb: int | None = None,
) -> list[Path]:
    """All scannable files under ``root`` (sorted, gitignore-aware)."""
    root = Path(root).resolve()
    rules = ignore or IgnoreRules(root)
    limit_bytes = max_file_kb * 1024 if max_file_kb else None
    found: list[Path] = []
    for path in sorted(root.rglob("*")):
        if len(found) >= max_files:
            break
        if not path.is_file() or path.is_symlink():
            continue
        if rules.is_ignored(path):
            continue
        if is_binary_path(path):
            continue
        if limit_bytes is not None:
            try:
                if path.stat().st_size > limit_bytes:
                    continue
            except OSError:
                continue
        found.append(path)
    return found


class BinaryFileError(ValueError):
    """The file is not UTF-8 text (binary data or another encoding)."""


def decode_utf8_text(data: bytes, *, truncated: bool = False) -> str:
    """Decode UTF-8, dropping a leading BOM and a character cut by truncation."""
    text = decode_utf8(data, allow_partial=truncated)
    if text is None:
        raise BinaryFileError("not valid UTF-8 text")
    return text


def read_text_file(path: Path, *, max_bytes: int = 400_000) -> str:
    """Read a UTF-8 text file, raising :class:`BinaryFileError` for binaries."""
    data = path.read_bytes()
    truncated = len(data) > max_bytes
    try:
        text = decode_utf8_text(data[:max_bytes], truncated=truncated)
    except BinaryFileError as exc:
        raise BinaryFileError(f"{path.name} is binary: {exc}") from exc
    if has_control_chars(text):
        raise BinaryFileError(f"{path.name} looks binary")
    return text


def _declared_dependencies(root: Path) -> dict[str, list[str]]:
    deps: dict[str, list[str]] = {}

    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError):
            data = {}
        project = data.get("project", {}) if isinstance(data, dict) else {}
        items: list[str] = list(project.get("dependencies", []) or [])
        for group in (project.get("optional-dependencies") or {}).values():
            items.extend(group or [])
        poetry = (data.get("tool", {}) or {}).get("poetry", {}) if isinstance(data, dict) else {}
        for name, spec in (poetry.get("dependencies") or {}).items():
            if name.lower() != "python":
                items.append(name if isinstance(spec, str) else f"{name} {spec}")
        for name, spec in (
            poetry.get("group", {}).get("dev", {}).get("dependencies") or {}
        ).items():
            items.append(name if isinstance(spec, str) else f"{name} {spec}")
        if items:
            deps["pyproject.toml"] = sorted({str(i) for i in items})

    for name in ("requirements.txt", "requirements-dev.txt"):
        candidate = root / name
        if not candidate.is_file():
            continue
        entries: list[str] = []
        try:
            for line in candidate.read_text(encoding="utf-8").splitlines():
                line = line.split("#", 1)[0].strip()
                if line and not line.startswith("-"):
                    entries.append(line)
        except OSError:
            continue
        if entries:
            deps[name] = entries

    package_json = root / "package.json"
    if package_json.is_file():
        try:
            data = json.loads(package_json.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}
        entries = []
        for section in ("dependencies", "devDependencies", "peerDependencies"):
            entries.extend(f"{k}@{v}" for k, v in (data.get(section) or {}).items())
        if entries:
            deps["package.json"] = sorted(entries)

    setup_py = root / "setup.py"
    if setup_py.is_file():
        try:
            text = setup_py.read_text(encoding="utf-8")
        except OSError:
            text = ""
        marker = "install_requires"
        if marker in text:
            start = text.find("[", text.find(marker))
            end = text.find("]", start) if start >= 0 else -1
            if start >= 0 and end > start:
                raw = text[start + 1 : end]
                entries = [part.strip().strip("'\"") for part in raw.split(",") if part.strip()]
                if entries:
                    deps["setup.py"] = entries
    return deps


def _detect_frameworks(
    root: Path, dependencies: dict[str, list[str]], files: set[str]
) -> list[str]:
    flat = " ".join(dep.lower() for items in dependencies.values() for dep in items)
    found: list[str] = []

    def add(name: str, condition: bool) -> None:
        if condition and name not in found:
            found.append(name)

    add("Django", "django" in flat or {"manage.py", "settings.py"} & files)
    add("Flask", "flask" in flat)
    add("FastAPI", "fastapi" in flat)
    add("SQLAlchemy", "sqlalchemy" in flat)
    add("Celery", "celery" in flat)
    add("Pydantic", "pydantic" in flat)
    add("pytest", "pytest" in flat)
    add("React", "react" in flat)
    add("Next.js", "next" in flat)
    add("Vue", "vue" in flat)
    add("Svelte", "svelte" in flat)
    add("Express", "express" in flat)
    add("Vite", "vite" in flat)
    add("TailwindCSS", "tailwindcss" in flat)
    return found


def _git_info(root: Path) -> dict[str, str]:
    """Branch/HEAD without invoking git (works for worktrees and bare repos)."""
    git_dir = root / ".git"
    if not git_dir.exists():
        return {"is_repo": "false"}
    info = {"is_repo": "true"}
    head_file = git_dir / "HEAD"
    try:
        head = head_file.read_text(encoding="utf-8").strip()
    except OSError:
        return info
    if head.startswith("ref: "):
        ref = head[5:]
        info["branch"] = ref.rsplit("/", 1)[-1]
        ref_file = git_dir / ref
        if ref_file.is_file():
            info["commit"] = ref_file.read_text(encoding="utf-8").strip()[:12]
    else:
        info["commit"] = head[:12]
        info["branch"] = "detached"
    return info


def _tree(root: Path, *, max_depth: int = 2, max_entries: int = 60) -> list[str]:
    lines: list[str] = []

    def walk(directory: Path, prefix: str, depth: int) -> None:
        if depth > max_depth or len(lines) >= max_entries:
            return
        try:
            entries = sorted(
                (e for e in directory.iterdir() if not e.name.startswith(".")),
                key=lambda e: (e.is_file(), e.name.lower()),
            )
        except OSError:
            return
        rules = IgnoreRules(root)
        entries = [e for e in entries if not rules.is_ignored(e)]
        for entry in entries[:20]:
            if len(lines) >= max_entries:
                return
            marker = "/" if entry.is_dir() else ""
            lines.append(f"{prefix}{entry.name}{marker}")
            if entry.is_dir() and depth < max_depth:
                walk(entry, prefix + "  ", depth + 1)

    walk(root, "", 0)
    return lines


def scan_project(
    root: Path | str,
    *,
    max_files: int = MAX_SCAN_FILES,
    max_file_kb: int = 512,
    include_tree: bool = True,
) -> ProjectProfile:
    """Walk ``root`` once and describe it.  Never modifies anything."""
    root = Path(root).resolve()
    if not root.is_dir():
        raise NotADirectoryError(f"not a directory: {root}")

    rules = IgnoreRules(root)
    files = iter_project_files(root, ignore=rules, max_files=max_files, max_file_kb=max_file_kb)

    languages: Counter[str] = Counter()
    total_bytes = 0
    total_lines = 0
    test_files: list[str] = []
    file_names: set[str] = set()

    for path in files:
        rel = path.relative_to(root).as_posix()
        file_names.add(rel)
        language = detect_language(path)
        if language != "Other":
            languages[language] += 1
        try:
            size = path.stat().st_size
        except OSError:
            continue
        total_bytes += size
        if size <= MAX_LINE_COUNT_BYTES and language not in {"JSON", "Other"}:
            try:
                total_lines += read_text_file(path, max_bytes=MAX_LINE_COUNT_BYTES).count("\n")
            except (OSError, ValueError):
                pass
        if (
            path.stem.startswith("test_")
            or path.stem.endswith("_test")
            or path.name in {"tests.py", "conftest.py"}
            or "tests/" in rel
            or "/tests/" in rel
        ):
            test_files.append(rel)

    dependencies = _declared_dependencies(root)
    important = [name for name in IMPORTANT_FILES if (root / name).is_file()]
    entry_points = [
        rel
        for rel in ("manage.py", "main.py", "__main__.py", "src/main.py", "app.py", "cli.py")
        if (root / rel).is_file()
    ]
    for candidate in files:
        if candidate.name == "__main__.py":
            rel = candidate.relative_to(root).as_posix()
            if rel not in entry_points:
                entry_points.append(rel)

    warnings: list[str] = []
    if len(files) >= max_files:
        warnings.append(f"scan stopped at {max_files} files")
    if (root / ".env").is_file():
        warnings.append(".env present (never indexed or sent to the model)")

    return ProjectProfile(
        root=str(root),
        name=root.name,
        languages=dict(languages.most_common()),
        frameworks=_detect_frameworks(root, dependencies, file_names),
        important_files=important,
        dependencies=dependencies,
        entry_points=sorted(set(entry_points)),
        test_files=sorted(test_files)[:100],
        stats={
            "files": len(files),
            "bytes": total_bytes,
            "lines": total_lines,
            "tests": len(test_files),
        },
        git=_git_info(root),
        tree=_tree(root) if include_tree else [],
        warnings=warnings,
    )


def git_status_short(root: Path, *, limit: int = 30) -> list[str]:
    """Read-only ``git status --short``; empty when git or the repo is absent."""
    try:
        completed = subprocess.run(
            ["git", "-C", str(root), "status", "--short"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if completed.returncode != 0:
        return []
    return completed.stdout.splitlines()[:limit]
