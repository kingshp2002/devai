"""Git integration: detection, status, diffs, checkpoints and safe rollback."""

from __future__ import annotations

import subprocess

import pytest

from devai.config import Settings
from devai.db.connection import open_db
from devai.gitops.checkpoints import CheckpointManager
from devai.gitops.repo import GitRepo
from devai.security.audit import AuditLog
from devai.security.backup import SnapshotManager
from devai.security.policy import SecurityPolicy
from devai.tools.base import ToolContext, ToolRegistry


def _git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True)


@pytest.fixture()
def repo_dir(tmp_path_factory):
    root = tmp_path_factory.mktemp("repo")
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "devai@example.test")
    _git(root, "config", "user.name", "DevAI Test")
    (root / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(root, "add", "app.py")
    _git(root, "commit", "-q", "-m", "initial")
    return root


def test_detect_repository_and_missing(tmp_path, repo_dir):
    assert GitRepo.discover(repo_dir) is not None
    assert GitRepo.discover(tmp_path) is None
    assert GitRepo.discover(repo_dir / "app.py") is not None


def test_status_reports_modified_and_untracked(repo_dir):
    repo = GitRepo.discover(repo_dir)
    assert repo.is_clean()

    (repo_dir / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    (repo_dir / "new.txt").write_text("x\n", encoding="utf-8")

    entries = repo.status()
    by_path = {entry.path: entry for entry in entries}
    assert by_path["app.py"].status == "modified"
    assert by_path["app.py"].staged is False
    assert by_path["new.txt"].untracked is True
    assert not repo.is_clean()
    assert "app.py" in repo.diff()


def test_checkpoint_and_rollback_restore_content(repo_dir):
    manager = CheckpointManager(repo_dir, repo_dir / "data" / "checkpoints")
    (repo_dir / "app.py").write_text("VALUE = 2\n", encoding="utf-8")  # user change

    checkpoint = manager.create("before edit", paths=["app.py"])
    assert checkpoint.files[0].path == "app.py"
    assert checkpoint.files[0].sha256

    (repo_dir / "app.py").write_text("VALUE = 3\n", encoding="utf-8")  # devai change
    manager.note_written(checkpoint.id, ["app.py"])

    report = manager.rollback(checkpoint.id)
    assert report.ok, report.summary()
    assert report.restored == ["app.py"]
    # The user's uncommitted change (2), not HEAD (1), is what comes back.
    assert (repo_dir / "app.py").read_text(encoding="utf-8") == "VALUE = 2\n"


def test_rollback_refuses_to_overwrite_later_user_edits(repo_dir):
    manager = CheckpointManager(repo_dir, repo_dir / "data" / "checkpoints")
    checkpoint = manager.create("before edit", paths=["app.py"])
    (repo_dir / "app.py").write_text("VALUE = 3\n", encoding="utf-8")
    manager.note_written(checkpoint.id, ["app.py"])

    (repo_dir / "app.py").write_text("VALUE = 99\n", encoding="utf-8")  # user edit after

    report = manager.rollback(checkpoint.id)
    assert not report.ok
    assert ("app.py", "modified after the DevAI edit; use --force") in report.skipped
    assert (repo_dir / "app.py").read_text(encoding="utf-8") == "VALUE = 99\n"

    forced = manager.rollback(checkpoint.id, force=True)
    assert forced.ok
    assert (repo_dir / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"


def test_rollback_deletes_created_files_only_when_unchanged(repo_dir):
    manager = CheckpointManager(repo_dir, repo_dir / "data" / "checkpoints")
    checkpoint = manager.create("create file", paths=["new.py"])

    (repo_dir / "new.py").write_text("X = 1\n", encoding="utf-8")
    manager.note_written(checkpoint.id, ["new.py"])
    report = manager.rollback(checkpoint.id)
    assert report.deleted == ["new.py"]
    assert not (repo_dir / "new.py").exists()

    second = manager.create("create again", paths=["other.py"])
    (repo_dir / "other.py").write_text("Y = 1\n", encoding="utf-8")
    manager.note_written(second.id, ["other.py"])
    (repo_dir / "other.py").write_text("Y = 2\n", encoding="utf-8")  # user edit
    skipped = manager.rollback(second.id)
    assert not skipped.ok
    assert (repo_dir / "other.py").exists()


def test_checkpoint_manifest_is_listed_and_readable(repo_dir):
    manager = CheckpointManager(repo_dir, repo_dir / "data" / "checkpoints")
    created = manager.create("first", paths=["app.py"])
    assert [item.id for item in manager.list()] == [created.id]
    assert manager.get(created.id).label == "first"
    assert manager.latest().id == created.id
    with pytest.raises(FileNotFoundError):
        manager.get("does-not-exist")


def _context(root, *, approve=True) -> ToolContext:
    settings = Settings(workspace_roots=str(root), data_dir=root / "data")
    settings.ensure_dirs()
    db_path = settings.data_path / "db" / "devai.db"
    open_db(db_path).close()
    return ToolContext(
        settings=settings,
        policy=SecurityPolicy(settings, approver=lambda request: approve, base=root),
        audit=AuditLog(db_path),
        snapshots=SnapshotManager(settings.data_path / "snapshots", db_path=db_path),
        db_path=db_path,
        project_root=root,
    )


def test_git_tool_is_read_only(repo_dir):
    registry = ToolRegistry(_context(repo_dir)).register_defaults()
    repo = GitRepo.discover(repo_dir)
    before = repo.status()

    status = registry.execute("git", {"action": "changes"})
    assert status.ok
    # DevAI's own data directory is untracked; the tracked tree is clean.
    assert "app.py" not in status.output
    assert registry.execute("git", {"action": "diff"}).ok
    # There is no mutating action on the read-only tool.
    assert not registry.execute("git", {"action": "commit"}).ok
    assert repo.status() == before


def test_git_commit_needs_approval(repo_dir):
    (repo_dir / "app.py").write_text("VALUE = 5\n", encoding="utf-8")
    registry = ToolRegistry(_context(repo_dir, approve=False)).register_defaults()

    denied = registry.execute("git_commit", {"message": "change value", "paths": ["app.py"]})
    assert not denied.ok
    assert "not approved" in denied.error
    assert (
        GitRepo.discover(repo_dir).head()
        == subprocess.run(
            ["git", "-C", str(repo_dir), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    )


def test_git_commit_commits_explicit_paths_after_approval(repo_dir):
    (repo_dir / "app.py").write_text("VALUE = 5\n", encoding="utf-8")
    registry = ToolRegistry(_context(repo_dir, approve=True)).register_defaults()

    result = registry.execute("git_commit", {"message": "change value", "paths": ["app.py"]})
    assert result.ok, result.error
    repo = GitRepo.discover(repo_dir)
    assert "app.py" not in [entry.path for entry in repo.status()]
    log = subprocess.run(
        ["git", "-C", str(repo_dir), "log", "-1", "--pretty=%s"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert log.strip() == "change value"


def test_checkpoint_tool_lists_and_rolls_back(repo_dir):
    registry = ToolRegistry(_context(repo_dir)).register_defaults()
    created = registry.execute(
        "checkpoint", {"action": "create", "label": "tool checkpoint", "paths": ["app.py"]}
    )
    assert created.ok, created.error
    checkpoint_id = created.data["checkpoint"]["id"]

    (repo_dir / "app.py").write_text("VALUE = 7\n", encoding="utf-8")
    listed = registry.execute("checkpoint", {"action": "list"})
    assert checkpoint_id in listed.output

    rolled = registry.execute("checkpoint", {"action": "rollback", "checkpoint_id": checkpoint_id})
    assert rolled.ok, rolled.error
    assert (repo_dir / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"


def test_checkpoint_rollback_requires_approval(repo_dir):
    registry = ToolRegistry(_context(repo_dir, approve=False)).register_defaults()
    created = CheckpointManager(repo_dir, repo_dir / "data" / "checkpoints").create(
        "manual", paths=["app.py"]
    )
    (repo_dir / "app.py").write_text("VALUE = 7\n", encoding="utf-8")

    denied = registry.execute("checkpoint", {"action": "rollback", "checkpoint_id": created.id})
    assert not denied.ok
    assert (repo_dir / "app.py").read_text(encoding="utf-8") == "VALUE = 7\n"
