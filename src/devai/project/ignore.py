"""``.gitignore``-compatible file filtering.

A small, dependency-free matcher: enough of the gitignore grammar to keep
``node_modules``, virtualenvs, caches and binaries out of the scan and the
index.  Rules are evaluated last-match-wins, exactly like git.
"""

from __future__ import annotations

import codecs
import re
from dataclasses import dataclass
from pathlib import Path

#: Never worth scanning: VCS internals, dependency trees and tool caches.
DEFAULT_IGNORE_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "env",
        "node_modules",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        ".nox",
        ".idea",
        "dist",
        "build",
        "site-packages",
        ".tools",
        "target",
    }
)

#: Project-local artefacts (DevAI's own runtime data and downloaded binaries).
DEFAULT_IGNORE_GLOBS = (
    "*.pyc",
    "*.pyo",
    "*.so",
    "*.dylib",
    "*.dll",
    "*.exe",
    "*.o",
    "*.a",
    "*.tar.zst",
    "*.tar.gz",
    "*.zip",
    "*.db",
    "*.db-wal",
    "*.db-shm",
    "*.sqlite",
    "*.sqlite3",
    "*.gguf",
)

#: Binary suffixes that must never be read as text.
BINARY_SUFFIXES = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".bmp",
        ".ico",
        ".svgz",
        ".pdf",
        ".mp3",
        ".mp4",
        ".mov",
        ".mkv",
        ".wav",
        ".ogg",
        ".ttf",
        ".otf",
        ".woff",
        ".woff2",
        ".so",
        ".a",
        ".o",
        ".bin",
        ".zst",
        ".gz",
        ".xz",
        ".7z",
        ".class",
        ".jar",
        ".wasm",
    }
)


@dataclass(frozen=True, slots=True)
class _Rule:
    regex: re.Pattern[str]
    negate: bool
    dir_only: bool
    anchored: bool


def _translate(pattern: str) -> str:
    """Glob -> regex fragment supporting ``**``, ``*``, ``?`` and ``[...]``."""
    out: list[str] = []
    i = 0
    while i < len(pattern):
        char = pattern[i]
        if char == "*":
            if pattern[i : i + 3] == "**/":
                out.append("(?:.*/)?")
                i += 3
                continue
            if pattern[i : i + 2] == "**":
                out.append(".*")
                i += 2
                continue
            out.append("[^/]*")
        elif char == "?":
            out.append("[^/]")
        elif char == "[":
            end = pattern.find("]", i + 1)
            if end == -1:
                out.append(re.escape(char))
            else:
                body = pattern[i + 1 : end]
                if body.startswith("!"):
                    body = "^" + body[1:]
                out.append(f"[{body}]")
                i = end
        elif char == "\\" and i + 1 < len(pattern):
            out.append(re.escape(pattern[i + 1]))
            i += 1
        else:
            out.append(re.escape(char))
        i += 1
    return "".join(out)


def parse_rules(lines: list[str]) -> list[_Rule]:
    rules: list[_Rule] = []
    for raw in lines:
        line = raw.rstrip("\n")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        line = line.strip()
        negate = line.startswith("!")
        if negate:
            line = line[1:]
        if not line:
            continue
        dir_only = line.endswith("/")
        line = line.rstrip("/")
        anchored = line.startswith("/") or "/" in line
        line = line.lstrip("/")
        if not line:
            continue
        body = _translate(line)
        prefix = "^" if anchored else "^(?:.*/)?"
        suffix = "(?:/.*)?$" if dir_only else "$"
        try:
            regex = re.compile(prefix + body + suffix)
        except re.error:
            continue
        rules.append(_Rule(regex, negate, dir_only, anchored))
    return rules


class IgnoreRules:
    """Layered ignore rules: built-in defaults + ``.gitignore`` + extras."""

    def __init__(self, root: Path, *, extra_patterns: list[str] | None = None) -> None:
        self.root = Path(root).resolve()
        self._default_globs = [re.compile("^" + _translate(g) + "$") for g in DEFAULT_IGNORE_GLOBS]
        self._rules: list[_Rule] = []
        gitignore = self.root / ".gitignore"
        if gitignore.is_file():
            try:
                self._rules.extend(parse_rules(gitignore.read_text(encoding="utf-8").splitlines()))
            except OSError:
                pass
        if extra_patterns:
            self._rules.extend(parse_rules(extra_patterns))

    def is_ignored(self, path: Path, *, is_dir: bool | None = None) -> bool:
        """True when ``path`` is excluded from scanning and indexing."""
        resolved = Path(path)
        try:
            rel = resolved.resolve().relative_to(self.root).as_posix()
        except (ValueError, OSError):
            return True
        if not rel or rel == ".":
            return False

        if is_dir is None:
            is_dir = resolved.is_dir()

        parts = rel.split("/")
        if any(part in DEFAULT_IGNORE_DIRS for part in parts):
            return True
        name = parts[-1]
        if any(regex.match(name) for regex in self._default_globs):
            return True
        if is_dir and name.endswith(".egg-info"):
            return True

        ignored = False
        for rule in self._rules:
            if rule.dir_only and not is_dir:
                # A dir-only rule still ignores everything below that dir.
                if not rule.regex.match(rel):
                    continue
            if rule.regex.match(rel):
                ignored = not rule.negate
        return ignored

    def filter(self, paths: list[Path]) -> list[Path]:
        return [p for p in paths if not self.is_ignored(p)]


def is_binary_path(path: Path) -> bool:
    return Path(path).suffix.lower() in BINARY_SUFFIXES


#: Characters that never appear in ordinary text (tab, LF, FF and CR are fine).
TEXT_CONTROL_CHARS = frozenset(chr(code) for code in (*range(0x20), 0x7F)) - {
    "\t",
    "\n",
    "\f",
    "\r",
}

#: Above this share of control characters a file is treated as binary.
MAX_CONTROL_RATIO = 0.05


def decode_utf8(data: bytes, *, allow_partial: bool = False) -> str | None:
    """Decode UTF-8 (dropping a leading BOM), or ``None`` when it is not UTF-8.

    ``allow_partial`` drops a single character left incomplete at the end,
    which is what a read cut on a byte boundary or a sampled prefix produces.
    """
    if data.startswith(codecs.BOM_UTF8):
        data = data[len(codecs.BOM_UTF8) :]
    decoder = codecs.getincrementaldecoder("utf-8")("strict")
    try:
        return decoder.decode(data, final=not allow_partial)
    except UnicodeDecodeError:
        return None


def has_control_chars(text: str) -> bool:
    """True for a NUL or an unusual share of other control characters."""
    if "\x00" in text:
        return True
    if not text:
        return False
    controls = sum(1 for char in text if char in TEXT_CONTROL_CHARS)
    return controls / len(text) > MAX_CONTROL_RATIO


def looks_binary(data: bytes) -> bool:
    """Decide whether ``data`` is binary rather than UTF-8 text.

    Content is *text* when it decodes as UTF-8 (a BOM is allowed and a
    character cut at the end is ignored) and carries no NUL and few control
    characters.  No ASCII assumption is made, so Persian, Arabic, Chinese,
    Cyrillic and emoji text are all correctly text.
    """
    text = decode_utf8(data, allow_partial=True)
    return text is None or has_control_chars(text)
