"""Read-mostly git access with an explicit, narrow write surface.

The agent needs to know what the user already changed *before* it edits
anything.  Everything here runs ``git`` with ``-C`` and never relies on the
process working directory.

Write operations (``commit``, ``add``) are only reachable from a tool that
requires approval; this module itself does not ask for permission, it just
refuses to do anything surprising.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class GitStatusEntry:
    """One porcelain v1 record: ``XY path``."""

    code: str
    path: str
    orig_path: str = ""

    @property
    def staged(self) -> bool:
        return self.code[0] not in {" ", "?"}

    @property
    def untracked(self) -> bool:
        return self.code == "??"

    @property
    def status(self) -> str:
        if self.untracked:
            return "untracked"
        if "D" in self.code:
            return "deleted"
        if "R" in self.code:
            return "renamed"
        if "A" in self.code:
            return "added"
        return "modified"

    def describe(self) -> str:
        extra = f" (from {self.orig_path})" if self.orig_path else ""
        return f"{self.code} {self.path} [{self.status}]{extra}"


def _run(args: list[str], *, cwd: Path, timeout: float = 30.0) -> tuple[int, str, str]:
    try:
        completed = subprocess.run(
            args,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, "", str(exc)
    return completed.returncode, completed.stdout, completed.stderr


class GitError(RuntimeError):
    """A git command failed in a way the caller must report."""


class GitRepo:
    """A discovered git working tree."""

    def __init__(self, root: Path, *, toplevel: Path | None = None) -> None:
        self.root = Path(root).resolve()
        self.toplevel = Path(toplevel or self.root).resolve()

    # --- discovery --------------------------------------------------------
    @classmethod
    def discover(cls, path: Path | str) -> GitRepo | None:
        """Return a repo when ``path`` is inside a git working tree."""
        start = Path(path).expanduser().resolve()
        if not start.is_dir():
            start = start.parent
        code, out, _ = _run(["git", "rev-parse", "--show-toplevel"], cwd=start, timeout=10)
        if code != 0 or not out.strip():
            return None
        toplevel = Path(out.strip()).resolve()
        return cls(start, toplevel=toplevel)

    def _git(self, *args: str, timeout: float = 30.0) -> tuple[int, str, str]:
        return _run(["git", "-C", str(self.toplevel), *args], cwd=self.toplevel, timeout=timeout)

    def _must(self, *args: str, timeout: float = 30.0) -> str:
        code, out, err = self._git(*args, timeout=timeout)
        if code != 0:
            raise GitError((err or out).strip()[:1000] or f"git {' '.join(args)} failed")
        return out

    # --- read -------------------------------------------------------------
    def is_repository(self) -> bool:
        return (self.toplevel / ".git").exists()

    def head(self) -> str:
        code, out, _ = self._git("rev-parse", "--verify", "HEAD")
        return out.strip() if code == 0 else ""

    def branch(self) -> str:
        code, out, _ = self._git("rev-parse", "--abbrev-ref", "HEAD")
        return out.strip() if code == 0 else ""

    def status(self) -> list[GitStatusEntry]:
        """Parse ``git status --porcelain=v1 -z`` (NUL separated, rename aware)."""
        code, out, err = self._git("status", "--porcelain=v1", "-z", "--untracked-files=all")
        if code != 0:
            raise GitError(err.strip()[:500] or "git status failed")
        entries: list[GitStatusEntry] = []
        fields = out.split("\0")
        index = 0
        while index < len(fields):
            record = fields[index]
            index += 1
            if len(record) < 4:
                continue
            code_part = record[:2]
            path = record[3:]
            orig = ""
            if code_part[0] in {"R", "C"} and index < len(fields):
                orig = fields[index]
                index += 1
            entries.append(GitStatusEntry(code=code_part, path=path, orig_path=orig))
        return entries

    def is_clean(self) -> bool:
        return not self.status()

    def changed_paths(self) -> list[str]:
        return [entry.path for entry in self.status()]

    def diff(
        self,
        *,
        paths: list[str] | None = None,
        staged: bool = False,
        stat: bool = False,
        max_chars: int = 20_000,
    ) -> str:
        """Unified diff of the working tree (or the index with ``staged``)."""
        args = ["diff", "--no-color", "--no-ext-diff"]
        if staged:
            args.append("--cached")
        if stat:
            args.append("--stat")
        if paths:
            args += ["--", *paths]
        code, out, err = self._git(*args)
        if code != 0:
            raise GitError(err.strip()[:500] or "git diff failed")
        if len(out) > max_chars:
            out = out[:max_chars] + f"\n... [{len(out) - max_chars} chars truncated]"
        return out

    def show_file(self, revision: str, path: str) -> bytes | None:
        """Content of ``path`` at ``revision``; ``None`` when absent."""
        code, _, _ = self._git("cat-file", "-e", f"{revision}:{path}", timeout=10)
        if code != 0:
            return None
        try:
            completed = subprocess.run(
                ["git", "-C", str(self.toplevel), "show", f"{revision}:{path}"],
                capture_output=True,
                timeout=20,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return completed.stdout if completed.returncode == 0 else None

    def is_tracked(self, path: str) -> bool:
        code, _, _ = self._git("ls-files", "--error-unmatch", "--", path, timeout=10)
        return code == 0

    def stash_create(self) -> str:
        """Commit object for the current tracked changes; never touches the tree.

        ``git stash create`` builds the commit and leaves the index and working
        tree exactly as they were, which makes it safe as a checkpoint.
        """
        code, out, err = self._git("stash", "create")
        if code != 0:
            raise GitError(err.strip()[:500] or "git stash create failed")
        return out.strip()

    # --- write (approval required by the caller) --------------------------
    def add(self, paths: list[str]) -> None:
        self._must("add", "--", *paths)

    def commit(self, message: str, *, paths: list[str] | None = None) -> str:
        """Commit staged changes (or only ``paths``) and return the new HEAD."""
        if not message.strip():
            raise GitError("commit message must not be empty")
        args = ["commit", "-m", message]
        if paths:
            args += ["--", *paths]
        self._must(*args)
        return self.head()

    def summary(self) -> dict[str, object]:
        entries = self.status()
        return {
            "root": str(self.toplevel),
            "branch": self.branch(),
            "head": self.head()[:12],
            "dirty": bool(entries),
            "changes": [entry.describe() for entry in entries],
        }
