"""Filesystem tools: read, list, glob, search, write, replace.

Writes always go through the snapshot manager first and always show what
changed, so a bad model edit is one command away from being undone.
"""

from __future__ import annotations

import difflib
import fnmatch
import re
from pathlib import Path
from typing import Any

from devai.errors import ApprovalDenied, SecurityError
from devai.project.ignore import IgnoreRules, is_binary_path
from devai.project.scanner import iter_project_files, read_text_file
from devai.security.policy import Permission
from devai.tools.base import Tool, ToolResult
from devai.utils.atomic_io import atomic_write_text
from devai.utils.tokens import truncate_to_tokens

MAX_READ_BYTES = 200_000
MAX_SEARCH_RESULTS = 60


class FileReadTool(Tool):
    name = "file_read"
    description = "Read a text file (optionally a line range). Never reads .env or keys."
    permission = Permission.READ
    args_hint = '{"path": "src/app.py", "start_line": 1, "end_line": 80}'

    def run(
        self,
        path: str,
        start_line: int | None = None,
        end_line: int | None = None,
        max_tokens: int = 3000,
    ) -> ToolResult:
        target = self._resolve(path, must_exist=True)
        if not target.is_file():
            return ToolResult.failure(f"not a file: {self.relative(target)}")
        try:
            text = read_text_file(target, max_bytes=MAX_READ_BYTES)
        except (ValueError, OSError) as exc:
            return ToolResult.failure(f"cannot read {self.relative(target)}: {exc}")

        lines = text.splitlines()
        total = len(lines)
        start = max(1, start_line or 1)
        end = min(total, end_line or total)
        if start > total:
            return ToolResult.failure(f"start_line {start} is past end of file ({total} lines)")
        selected = "\n".join(lines[start - 1 : end])
        truncated = truncate_to_tokens(selected, max_tokens)
        header = f"{self.relative(target)} (lines {start}-{end} of {total})\n"
        return ToolResult.success(header + truncated, lines=total, path=self.relative(target))


class ListDirTool(Tool):
    name = "list_dir"
    description = "List one directory (files, dirs, sizes)."
    permission = Permission.READ
    args_hint = '{"path": "."}'

    def run(self, path: str = ".") -> ToolResult:
        target = self._resolve(path, must_exist=True)
        if not target.is_dir():
            return ToolResult.failure(f"not a directory: {self.relative(target)}")
        rules = IgnoreRules(self.context.project_root)
        entries: list[str] = []
        try:
            children = sorted(target.iterdir(), key=lambda p: (p.is_file(), p.name.lower()))
        except OSError as exc:
            return ToolResult.failure(f"cannot list: {exc}")
        for child in children:
            if rules.is_ignored(child):
                continue
            if child.is_dir():
                entries.append(f"{child.name}/")
            else:
                try:
                    size = child.stat().st_size
                except OSError:
                    size = 0
                entries.append(f"{child.name}  ({size} B)")
        listing = "\n".join(entries) or "(empty)"
        return ToolResult.success(f"{self.relative(target)}/\n{listing}", count=len(entries))


class GlobTool(Tool):
    name = "glob"
    description = "Find files by glob pattern (e.g. '**/*.py', 'tests/*')."
    permission = Permission.READ
    args_hint = '{"pattern": "**/*.py", "limit": 40}'

    def run(self, pattern: str, limit: int = 40) -> ToolResult:
        root = self.context.project_root
        rules = IgnoreRules(root)
        matches: list[str] = []
        for path in iter_project_files(root, ignore=rules, max_files=4000):
            rel = path.relative_to(root).as_posix()
            if fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(path.name, pattern):
                matches.append(rel)
                if len(matches) >= limit:
                    break
        if not matches:
            return ToolResult.success(f"no files match {pattern!r}", count=0)
        return ToolResult.success("\n".join(matches), count=len(matches))


class CodeSearchTool(Tool):
    name = "code_search"
    description = "Regex search across project files; returns path:line and the matching line."
    permission = Permission.READ
    args_hint = '{"pattern": "def handle_", "glob": "*.py", "limit": 30}'

    def run(
        self, pattern: str, glob: str = "*", limit: int = 30, case_sensitive: bool = False
    ) -> ToolResult:
        try:
            regex = re.compile(pattern, 0 if case_sensitive else re.IGNORECASE)
        except re.error as exc:
            return ToolResult.failure(f"invalid regex: {exc}")
        root = self.context.project_root
        rules = IgnoreRules(root)
        limit = max(1, min(limit, MAX_SEARCH_RESULTS))
        results: list[str] = []
        files_scanned = 0

        for path in iter_project_files(root, ignore=rules, max_files=4000):
            if glob not in ("*", "") and not fnmatch.fnmatch(path.name, glob):
                rel = path.relative_to(root).as_posix()
                if not fnmatch.fnmatch(rel, glob):
                    continue
            if is_binary_path(path):
                continue
            try:
                if path.stat().st_size > MAX_READ_BYTES:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            files_scanned += 1
            rel = path.relative_to(root).as_posix()
            for number, line in enumerate(text.splitlines(), start=1):
                if regex.search(line):
                    results.append(f"{rel}:{number}: {line.strip()[:200]}")
                    if len(results) >= limit:
                        break
            if len(results) >= limit:
                break

        if not results:
            return ToolResult.success(
                f"no matches for {pattern!r} in {files_scanned} files", count=0
            )
        return ToolResult.success("\n".join(results), count=len(results), files=files_scanned)


def _unified_diff(old: str, new: str, path: str) -> str:
    diff = difflib.unified_diff(
        old.splitlines(keepends=True),
        new.splitlines(keepends=True),
        fromfile=f"a/{path}",
        tofile=f"b/{path}",
        n=3,
    )
    return "".join(diff)


class _WriteBase(Tool):
    permission = Permission.WRITE

    def _prepare(self, path: str) -> Path:
        target = self.context.policy.resolve(path)
        if target.is_dir():
            raise SecurityError(f"{self.relative(target)} is a directory")
        if not target.parent.exists():
            raise SecurityError(f"parent directory does not exist: {self.relative(target.parent)}")
        return target

    def _apply(self, target: Path, new_text: str, *, reason: str) -> ToolResult:
        rel = self.relative(target)
        old_text = ""
        existed = target.is_file()
        if existed:
            try:
                old_text = target.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                return ToolResult.failure(f"cannot read existing file: {exc}")
        if old_text == new_text:
            return ToolResult.success(f"{rel} unchanged", path=rel, changed=False)

        diff = _unified_diff(old_text, new_text, rel)
        self.context.policy.require(
            Permission.WRITE,
            f"write {rel}",
            detail=diff[:1500],
            path=target,
        )
        if existed:
            self.context.snapshots.snapshot_file(
                target, root=self.context.project_root, reason=reason
            )
        try:
            atomic_write_text(target, new_text)
        except OSError as exc:
            return ToolResult.failure(f"cannot write {rel}: {exc}")

        secrets = self.context.policy.scan_for_secrets(new_text)
        note = f"\nWARNING: possible secret in content: {', '.join(secrets)}" if secrets else ""
        added = sum(
            1 for line in diff.splitlines() if line.startswith("+") and not line.startswith("+++")
        )
        removed = sum(
            1 for line in diff.splitlines() if line.startswith("-") and not line.startswith("---")
        )
        return ToolResult.success(
            f"wrote {rel} (+{added}/-{removed}){note}\n{diff[:4000]}",
            path=rel,
            changed=True,
            added=added,
            removed=removed,
            diff=diff[:8000],
            secrets=secrets,
        )


class FileWriteTool(_WriteBase):
    name = "file_write"
    description = "Create or overwrite a file with full content (snapshot + diff + approval)."
    args_hint = '{"path": "src/new.py", "content": "..."}'

    def run(self, path: str, content: str) -> ToolResult:
        try:
            target = self._prepare(path)
        except (SecurityError, FileNotFoundError) as exc:
            return ToolResult.failure(str(exc))
        try:
            return self._apply(target, content, reason=f"write {path}")
        except ApprovalDenied as exc:  # a tool never raises
            return ToolResult.failure(str(exc))


class FileReplaceTool(_WriteBase):
    name = "file_replace"
    description = "Replace an exact snippet in an existing file. `old` must occur exactly once."
    args_hint = '{"path": "src/app.py", "old": "x = 1", "new": "x = 2"}'

    def run(self, path: str, old: str, new: str) -> ToolResult:
        try:
            target = self._prepare(path)
        except (SecurityError, FileNotFoundError) as exc:
            return ToolResult.failure(str(exc))
        if not target.is_file():
            return ToolResult.failure(f"{self.relative(target)} does not exist; use file_write")
        if not old:
            return ToolResult.failure("`old` must not be empty")
        try:
            text = target.read_text(encoding="utf-8")
        except OSError as exc:
            return ToolResult.failure(f"cannot read {self.relative(target)}: {exc}")
        occurrences = text.count(old)
        if occurrences == 0:
            return ToolResult.failure("`old` snippet not found (whitespace must match exactly)")
        if occurrences > 1:
            return ToolResult.failure(
                f"`old` occurs {occurrences} times; include more context to make it unique"
            )
        try:
            return self._apply(target, text.replace(old, new, 1), reason=f"replace {path}")
        except ApprovalDenied as exc:  # a tool never raises
            return ToolResult.failure(str(exc))


def _coerce_args(args: dict[str, Any]) -> dict[str, Any]:  # pragma: no cover - helper
    return args
