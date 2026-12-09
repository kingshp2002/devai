"""Checkpoints: a restore point taken before DevAI modifies anything.

A checkpoint is a directory under ``data/checkpoints/<id>`` with:

* ``manifest.json`` — what was captured, the git HEAD/branch and, when the
  project is a repo, a ``git stash create`` commit of the tracked changes,
* ``files/<path>`` — byte copies of every file DevAI is about to touch.

Rollback restores those copies.  It refuses to overwrite a file that changed
after DevAI wrote it, unless ``force`` is set: user modifications always win.
Files DevAI created are deleted only when their content is still exactly what
DevAI wrote.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import shutil
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from devai.gitops.repo import GitError, GitRepo
from devai.security.policy import is_secret_path

MANIFEST = "manifest.json"
DEFAULT_MAX_CHECKPOINTS = 30


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    try:
        return sha256_bytes(Path(path).read_bytes())
    except OSError:
        return ""


@dataclass(slots=True)
class CheckpointFile:
    """One captured path and the hashes needed to restore it safely."""

    path: str
    existed: bool
    sha256: str = ""
    backup: str = ""
    written_sha256: str = ""  # filled in after DevAI writes

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(slots=True)
class Checkpoint:
    id: str
    label: str
    created_at: str
    root: str
    git_head: str = ""
    git_branch: str = ""
    git_stash: str = ""
    files: list[CheckpointFile] = field(default_factory=list)
    created: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def path(self) -> str:
        return ""

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "label": self.label,
            "created_at": self.created_at,
            "root": self.root,
            "git_head": self.git_head,
            "git_branch": self.git_branch,
            "git_stash": self.git_stash,
            "files": [item.to_dict() for item in self.files],
            "created": list(self.created),
            "notes": list(self.notes),
        }

    def describe(self) -> str:
        return (
            f"{self.id} [{self.label}] {len(self.files)} file(s), "
            f"{len(self.created)} created, git {self.git_branch or '-'}"
        )


@dataclass(slots=True)
class RollbackReport:
    checkpoint_id: str
    restored: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.skipped

    def summary(self) -> str:
        lines = [f"rollback {self.checkpoint_id}:"]
        lines += [f"  restored {path}" for path in self.restored]
        lines += [f"  deleted  {path}" for path in self.deleted]
        lines += [f"  skipped  {path}: {reason}" for path, reason in self.skipped]
        if not (self.restored or self.deleted or self.skipped):
            lines.append("  nothing to do")
        return "\n".join(lines)

    def to_dict(self) -> dict[str, object]:
        return {
            "checkpoint_id": self.checkpoint_id,
            "restored": self.restored,
            "deleted": self.deleted,
            "skipped": [{"path": p, "reason": r} for p, r in self.skipped],
        }


class CheckpointManager:
    """Create, list and roll back checkpoints for one project root."""

    def __init__(
        self,
        root: Path | str,
        directory: Path | str,
        *,
        max_checkpoints: int = DEFAULT_MAX_CHECKPOINTS,
    ) -> None:
        self.root = Path(root).resolve()
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.max_checkpoints = max_checkpoints
        self.repo = GitRepo.discover(self.root)

    # --- create -----------------------------------------------------------
    def create(self, label: str, *, paths: list[str] | None = None) -> Checkpoint:
        """Capture ``paths`` (or every dirty file) before editing."""
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        checkpoint_id = f"{stamp}-{secrets.token_hex(2)}"
        target = self.dir / checkpoint_id
        (target / "files").mkdir(parents=True, exist_ok=True)

        clean_label = (label or "checkpoint").strip()[:120]
        checkpoint = Checkpoint(
            id=checkpoint_id,
            label=clean_label,
            created_at=datetime.now(UTC).isoformat(timespec="seconds"),
            root=str(self.root),
        )

        if self.repo is not None:
            checkpoint.git_head = self.repo.head()
            checkpoint.git_branch = self.repo.branch()
            try:
                checkpoint.git_stash = self.repo.stash_create()
            except GitError as exc:
                checkpoint.notes.append(f"git checkpoint unavailable: {exc}")
            if not checkpoint.git_stash:
                checkpoint.notes.append("working tree had no tracked changes at capture time")

        captured = self._capture_paths(paths)
        for rel, source in captured.items():
            backup = target / "files" / rel
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, backup)
            checkpoint.files.append(
                CheckpointFile(
                    path=rel,
                    existed=True,
                    sha256=sha256_file(source),
                    backup=str(backup.relative_to(target)),
                )
            )

        if paths:
            for rel in paths:
                normalized = self._normalize(rel)
                if normalized and normalized not in captured:
                    checkpoint.files.append(CheckpointFile(path=normalized, existed=False))

        self._write(checkpoint, target)
        self.prune()
        return checkpoint

    def _capture_paths(self, paths: list[str] | None) -> dict[str, Path]:
        if paths is None:
            if self.repo is None:
                return {}
            return {
                entry.path: self.root / entry.path
                for entry in self.repo.status()
                if entry.status != "deleted" and (self.root / entry.path).is_file()
            }
        found: dict[str, Path] = {}
        for raw in paths:
            rel = self._normalize(raw)
            if not rel:
                continue
            candidate = (self.root / rel).resolve()
            if candidate.is_file():
                found[rel] = candidate
        return found

    def _normalize(self, raw: str) -> str:
        """Project-relative POSIX path, or ``""`` when unsafe/secret."""
        if not raw:
            return ""
        candidate = Path(raw).expanduser()
        resolved = (candidate if candidate.is_absolute() else self.root / candidate).resolve()
        try:
            rel = resolved.relative_to(self.root).as_posix()
        except ValueError:
            return ""
        if rel.startswith("..") or is_secret_path(resolved):
            return ""
        return rel

    # --- read -------------------------------------------------------------
    def get(self, checkpoint_id: str) -> Checkpoint:
        manifest = self.dir / checkpoint_id / MANIFEST
        if not manifest.is_file():
            raise FileNotFoundError(f"unknown checkpoint: {checkpoint_id}")
        data = json.loads(manifest.read_text(encoding="utf-8"))
        files = [CheckpointFile(**item) for item in data.pop("files", [])]
        return Checkpoint(**data, files=files)

    def list(self, limit: int = 20) -> list[Checkpoint]:
        found: list[Checkpoint] = []
        for manifest in sorted(self.dir.glob(f"*/{MANIFEST}"), reverse=True):
            try:
                found.append(self.get(manifest.parent.name))
            except (OSError, ValueError, TypeError):
                continue
            if len(found) >= limit:
                break
        return found

    def latest(self) -> Checkpoint | None:
        items = self.list(limit=1)
        return items[0] if items else None

    # --- update -----------------------------------------------------------
    def note_written(self, checkpoint_id: str, paths: list[str]) -> None:
        """Record what DevAI wrote, so rollback can detect later user edits."""
        try:
            checkpoint = self.get(checkpoint_id)
        except (FileNotFoundError, ValueError):
            return
        target = self.dir / checkpoint_id
        existing = {item.path for item in checkpoint.files}
        for raw in paths:
            rel = self._normalize(raw)
            if not rel:
                continue
            current = self.root / rel
            digest = sha256_file(current) if current.is_file() else ""
            for item in checkpoint.files:
                if item.path == rel:
                    item.written_sha256 = digest
                    break
            else:
                checkpoint.created.append(rel)
            if rel not in existing:
                existing.add(rel)
        self._write(checkpoint, target)

    # --- rollback ---------------------------------------------------------
    def rollback(self, checkpoint_id: str, *, force: bool = False) -> RollbackReport:
        """Restore the captured files, protecting anything the user touched."""
        checkpoint = self.get(checkpoint_id)
        report = RollbackReport(checkpoint_id=checkpoint_id)
        directory = self.dir / checkpoint_id

        for item in checkpoint.files:
            rel = self._normalize(item.path)
            if not rel:
                report.skipped.append((item.path, "outside project or secret file"))
                continue
            destination = (self.root / rel).resolve()
            if not item.existed:
                self._delete_created(item, destination, report, force=force)
                continue
            backup = directory / item.backup if item.backup else None
            if backup is None or not backup.is_file():
                report.skipped.append((rel, "backup payload missing"))
                continue
            current = sha256_file(destination)
            if not force and item.written_sha256 and current and current != item.written_sha256:
                report.skipped.append((rel, "modified after the DevAI edit; use --force"))
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(backup, destination)
            report.restored.append(rel)

        for rel in checkpoint.created:
            destination = (self.root / rel).resolve()
            match = next((f for f in checkpoint.files if f.path == rel), None)
            self._delete_created(match, destination, report, force=force)

        self.prune()
        return report

    def _delete_created(
        self,
        item: CheckpointFile | None,
        destination: Path,
        report: RollbackReport,
        *,
        force: bool,
    ) -> None:
        rel = destination.relative_to(self.root).as_posix()
        if not destination.is_file():
            return
        expected = item.written_sha256 if item is not None else ""
        if not force and expected and sha256_file(destination) != expected:
            report.skipped.append((rel, "created file changed after DevAI wrote it"))
            return
        if destination.name == ".env" or is_secret_path(destination):
            report.skipped.append((rel, "secret file left in place"))
            return
        destination.unlink()
        report.deleted.append(rel)

    # --- maintenance ------------------------------------------------------
    def _write(self, checkpoint: Checkpoint, target: Path) -> None:
        payload = checkpoint.to_dict()
        payload.pop("path", None)
        (target / MANIFEST).write_text(
            json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
        )

    def prune(self) -> None:
        if self.max_checkpoints <= 0:
            return
        manifests = sorted(self.dir.glob(f"*/{MANIFEST}"), reverse=True)
        for manifest in manifests[self.max_checkpoints :]:
            shutil.rmtree(manifest.parent, ignore_errors=True)
