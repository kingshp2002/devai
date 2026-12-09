"""File snapshots so every edit can be rolled back.

A snapshot is a directory under ``data/snapshots`` containing the copied files
plus a ``manifest.json``.  Restoring is a plain copy back; nothing is deleted.
Snapshots are pruned to a configurable count so a long session cannot fill the
disk.
"""

from __future__ import annotations

import json
import logging
import secrets
import shutil
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

DEFAULT_MAX_SNAPSHOTS = 50


@dataclass(slots=True)
class Snapshot:
    id: str
    created_at: str
    reason: str
    root: str
    path: str
    files: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


class SnapshotManager:
    """Creates, lists and restores file snapshots."""

    def __init__(
        self,
        snapshots_dir: Path,
        *,
        db_path: Path | None = None,
        max_snapshots: int = DEFAULT_MAX_SNAPSHOTS,
        logger: logging.Logger | None = None,
    ) -> None:
        self.dir = Path(snapshots_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self.max_snapshots = max_snapshots
        self.logger = logger or logging.getLogger("devai.backup")

    # --- create -----------------------------------------------------------
    def snapshot_file(self, source: Path, *, root: Path, reason: str = "edit") -> Snapshot:
        source = Path(source)
        if not source.is_file():
            raise FileNotFoundError(f"cannot snapshot missing file: {source}")
        root = Path(root).resolve()
        try:
            rel = source.resolve().relative_to(root).as_posix()
        except ValueError:
            rel = source.name
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        snapshot_id = f"{stamp}-{secrets.token_hex(2)}"
        target_dir = self.dir / snapshot_id
        (target_dir / "files" / Path(rel).parent).mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target_dir / "files" / rel)
        snapshot = Snapshot(
            id=snapshot_id,
            created_at=datetime.now(UTC).isoformat(timespec="seconds"),
            reason=reason,
            root=str(root),
            path=str(target_dir),
            files=[rel],
        )
        (target_dir / "manifest.json").write_text(
            json.dumps(snapshot.to_dict(), indent=2), encoding="utf-8"
        )
        self._record(snapshot)
        self.prune()
        self.logger.info("snapshot %s of %s (%s)", snapshot_id, rel, reason)
        return snapshot

    def _record(self, snapshot: Snapshot) -> None:
        if self.db_path is None:
            return
        try:
            from devai.db.connection import session

            with session(self.db_path) as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO snapshots(id, created_at, reason, root, path, files)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        snapshot.id,
                        snapshot.created_at,
                        snapshot.reason,
                        snapshot.root,
                        snapshot.path,
                        json.dumps(snapshot.files),
                    ),
                )
        except Exception as exc:  # the manifest on disk is authoritative
            self.logger.warning("could not record snapshot in db: %s", exc)

    # --- read -------------------------------------------------------------
    def get(self, snapshot_id: str) -> Snapshot:
        manifest = self.dir / snapshot_id / "manifest.json"
        if not manifest.is_file():
            raise FileNotFoundError(f"unknown snapshot: {snapshot_id}")
        data = json.loads(manifest.read_text(encoding="utf-8"))
        return Snapshot(**data)

    def list(self, limit: int = 10) -> list[Snapshot]:
        found: list[Snapshot] = []
        for manifest in sorted(self.dir.glob("*/manifest.json"), reverse=True):
            try:
                found.append(Snapshot(**json.loads(manifest.read_text(encoding="utf-8"))))
            except (OSError, ValueError, TypeError):
                continue
            if len(found) >= limit:
                break
        return found

    # --- restore ----------------------------------------------------------
    def restore(self, snapshot_id: str) -> list[Path]:
        snapshot = self.get(snapshot_id)
        root = Path(snapshot.root)
        restored: list[Path] = []
        for rel in snapshot.files:
            source = Path(snapshot.path) / "files" / rel
            destination = (root / rel).resolve()
            if not str(destination).startswith(str(root)):
                raise ValueError(f"manifest escapes root: {rel}")
            if not source.is_file():
                raise FileNotFoundError(f"snapshot payload missing: {source}")
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
            restored.append(destination)
        self.logger.info("restored snapshot %s (%d files)", snapshot_id, len(restored))
        return restored

    def prune(self) -> int:
        """Delete the oldest snapshots beyond ``max_snapshots``."""
        if self.max_snapshots <= 0:
            return 0
        manifests = sorted(self.dir.glob("*/manifest.json"), reverse=True)
        removed = 0
        for manifest in manifests[self.max_snapshots :]:
            shutil.rmtree(manifest.parent, ignore_errors=True)
            removed += 1
        return removed
