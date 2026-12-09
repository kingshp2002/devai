"""Git tools: read-only inspection, checkpoints/rollback and approval-gated commit.

``git`` stays read-only on purpose.  Mutations live in ``checkpoint`` and
``git_commit`` so a model can never mutate the repo through a tool it thinks is
harmless.
"""

from __future__ import annotations

from devai.errors import ApprovalDenied
from devai.gitops.checkpoints import CheckpointManager
from devai.gitops.repo import GitError, GitRepo
from devai.security.policy import Permission
from devai.tools.base import Tool, ToolResult
from devai.tools.shell import run_command

ACTIONS = {"status", "diff", "log", "show", "branch", "changes"}


class GitAnalyzerTool(Tool):
    name = "git"
    description = "Read-only git: status | diff | log | show | branch | changes. Never mutates."
    permission = Permission.READ
    args_hint = '{"action": "diff", "path": "src/app.py"}'

    def run(self, action: str = "status", path: str = "", limit: int = 40) -> ToolResult:
        action = action.strip().lower()
        if action not in ACTIONS:
            return ToolResult.failure(
                f"unsupported action {action!r} (use: {', '.join(sorted(ACTIONS))})"
            )
        repo = GitRepo.discover(self.context.project_root)
        if repo is None:
            return ToolResult.failure(
                f"{self.context.project_root} is not a git repository; "
                "checkpoints fall back to file snapshots"
            )

        if action == "changes":
            entries = repo.status()
            if not entries:
                return ToolResult.success("working tree clean", count=0)
            lines = [f"{entry.describe()}" for entry in entries]
            return ToolResult.success("\n".join(lines), count=len(entries))

        args = ["git", "-C", str(repo.toplevel)]
        if action == "status":
            args += ["status", "--short", "--branch", "--untracked-files=all"]
        elif action == "diff":
            args += ["diff", "--no-color", "--stat", "--patch"]
        elif action == "log":
            args += ["log", f"-{max(1, min(limit, 100))}", "--oneline", "--decorate"]
        elif action == "branch":
            args += ["branch", "--all", "--no-color"]
        else:  # show
            args += ["show", "--stat", "--patch", path or "HEAD"]

        if path and action == "diff":
            try:
                resolved = self._resolve(path)
            except Exception as exc:
                return ToolResult.failure(str(exc))
            args += ["--", str(resolved)]

        code, stdout, stderr, timed_out = run_command(" ".join(args), cwd=repo.toplevel, timeout=20)
        if timed_out:
            return ToolResult.failure("git timed out")
        text = (stdout + ("\n" + stderr if stderr.strip() else "")).strip()
        if code != 0:
            return ToolResult.failure(f"git {action} failed: {text[:1000]}")
        return ToolResult.success(text[:8000] or "(no output)", action=action)


class CheckpointTool(Tool):
    """Create/list/inspect/roll back checkpoints; only rollback asks for consent."""

    name = "checkpoint"
    description = (
        "Restore points before edits: create | list | show | rollback. "
        "Rollback refuses to overwrite files changed after DevAI wrote them."
    )
    permission = Permission.WRITE
    args_hint = '{"action": "create", "label": "before add model", "paths": ["shop/models.py"]}'

    def _manager(self) -> CheckpointManager:
        return CheckpointManager(
            self.context.project_root,
            self.context.settings.data_path / "checkpoints",
            max_checkpoints=self.context.settings.checkpoint_limit,
        )

    def run(
        self,
        action: str = "list",
        label: str = "",
        paths: list[str] | None = None,
        checkpoint_id: str = "",
        force: bool = False,
    ) -> ToolResult:
        action = action.strip().lower()
        try:
            manager = self._manager()
            if action == "create":
                checkpoint = manager.create(label or "manual", paths=paths)
                return ToolResult.success(
                    f"checkpoint {checkpoint.describe()} at {checkpoint.id}",
                    checkpoint=checkpoint.to_dict(),
                )
            if action == "list":
                items = manager.list()
                if not items:
                    return ToolResult.success("no checkpoints yet", count=0)
                return ToolResult.success(
                    "\n".join(item.describe() for item in items), count=len(items)
                )
            if action == "show":
                checkpoint = manager.get(checkpoint_id or (manager.latest() or _missing()).id)
                return ToolResult.success(
                    "\n".join(
                        [
                            checkpoint.describe(),
                            f"created: {checkpoint.created_at}",
                            f"head: {checkpoint.git_head or '-'}",
                            f"stash: {checkpoint.git_stash or '-'}",
                            *[f"  file {item.path}" for item in checkpoint.files],
                            *[f"  created {path}" for path in checkpoint.created],
                            *[f"  note {note}" for note in checkpoint.notes],
                        ]
                    ),
                    checkpoint=checkpoint.to_dict(),
                )
            if action == "rollback":
                try:
                    self.context.policy.require(
                        Permission.WRITE,
                        f"roll back checkpoint {checkpoint_id or 'latest'}",
                        detail="file contents will be restored from the checkpoint",
                    )
                except ApprovalDenied as exc:
                    return ToolResult.failure(str(exc))
                target = checkpoint_id or (manager.latest() or _missing()).id
                report = manager.rollback(target, force=force)
                return ToolResult(
                    ok=report.ok,
                    output=report.summary(),
                    error="" if report.ok else "some files were skipped",
                    data=report.to_dict(),
                )
        except (FileNotFoundError, GitError, ValueError) as exc:
            return ToolResult.failure(str(exc))
        return ToolResult.failure(f"unsupported action {action!r} (use create|list|show|rollback)")


class GitCommitTool(Tool):
    """Stage explicit paths and commit — always after a separate approval."""

    name = "git_commit"
    description = "Commit staged changes after explicit approval. Never pushes."
    permission = Permission.WRITE
    args_hint = '{"message": "add product model", "paths": ["shop/models.py"]}'

    def run(self, message: str, paths: list[str] | None = None) -> ToolResult:
        repo = GitRepo.discover(self.context.project_root)
        if repo is None:
            return ToolResult.failure("not a git repository")
        if not message.strip():
            return ToolResult.failure("commit message must not be empty")

        relative: list[str] = []
        for raw in paths or []:
            try:
                resolved = self._resolve(raw, must_exist=True)
            except Exception as exc:
                return ToolResult.failure(str(exc))
            relative.append(resolved.relative_to(repo.toplevel).as_posix())

        entries = repo.status()
        if not entries:
            return ToolResult.failure("nothing to commit (working tree clean)")
        command = f"git add -- {' '.join(relative) or '.'} && git commit -m {message[:80]!r}"
        try:
            self.context.policy.require(
                Permission.WRITE,
                "git commit",
                detail=f"{len(entries)} change(s): "
                + ", ".join(entry.path for entry in entries[:8]),
                command=command,
            )
        except ApprovalDenied as exc:
            return ToolResult.failure(str(exc))

        try:
            if relative:
                repo.add(relative)
            sha = repo.commit(message, paths=relative or None)
        except GitError as exc:
            return ToolResult.failure(str(exc))
        return ToolResult.success(f"committed {sha[:12]}: {message.splitlines()[0]}", commit=sha)


def _missing():
    raise FileNotFoundError("no checkpoint exists yet")
