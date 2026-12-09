"""Tools: path safety, approvals, diffs, backups and command gating."""

from __future__ import annotations

import pytest

from devai.config import Settings
from devai.db.connection import open_db
from devai.security.audit import AuditLog
from devai.security.backup import SnapshotManager
from devai.security.policy import SecurityPolicy
from devai.tools.base import ToolContext, ToolRegistry


def _context(tmp_path, *, approve: bool = True) -> ToolContext:
    settings = Settings(workspace_roots=str(tmp_path), data_dir=tmp_path / "data")
    settings.ensure_dirs()
    db_path = settings.data_path / "db" / "devai.db"
    open_db(db_path).close()  # schema must exist before the audit log writes
    return ToolContext(
        settings=settings,
        policy=SecurityPolicy(settings, approver=lambda request: approve),
        audit=AuditLog(db_path),
        snapshots=SnapshotManager(
            settings.data_path / "snapshots", db_path=db_path, max_snapshots=5
        ),
        db_path=db_path,
        project_root=tmp_path,
    )


@pytest.fixture()
def registry(tmp_path):
    return ToolRegistry(_context(tmp_path)).register_defaults()


def test_registry_registers_the_full_toolset(registry):
    names = set(registry.names())
    expected = {
        "file_read",
        "list_dir",
        "glob",
        "code_search",
        "file_write",
        "file_replace",
        "terminal",
        "python_exec",
        "test_run",
        "git",
        "dependency_audit",
        "format_code",
        "project_scan",
    }
    assert expected <= names
    assert "file_read [read]" in registry.prompt_help()


def test_unknown_tool_is_reported_and_audited(registry):
    result = registry.execute("nope", {})
    assert not result.ok
    assert "unknown tool" in result.error
    recent = registry.context.audit.recent(5)
    assert recent[0]["allowed"] == 0


def test_file_write_creates_file_with_diff(tmp_path, registry):
    target = tmp_path / "notes.txt"
    result = registry.execute("file_write", {"path": str(target), "content": "hello\n"})

    assert result.ok, result.error
    assert target.read_text(encoding="utf-8") == "hello\n"
    assert result.data["changed"] is True
    assert "+hello" in result.data["diff"]
    # A new file needs no backup; the next edit of an existing file does.
    rewrote = registry.execute("file_write", {"path": str(target), "content": "hello world\n"})
    assert rewrote.ok
    snapshots = [p for p in (tmp_path / "data" / "snapshots").iterdir() if p.is_dir()]
    assert len(snapshots) == 1


def test_file_write_is_idempotent(tmp_path, registry):
    target = tmp_path / "notes.txt"
    registry.execute("file_write", {"path": str(target), "content": "same\n"})
    result = registry.execute("file_write", {"path": str(target), "content": "same\n"})
    assert result.ok
    assert result.data["changed"] is False


def test_file_write_blocks_path_outside_workspace(tmp_path, registry):
    result = registry.execute(
        "file_write", {"path": str(tmp_path.parent / "escape.txt"), "content": "x"}
    )
    assert not result.ok
    assert "outside the workspace" in result.error


def test_file_write_refuses_secret_files(tmp_path, registry):
    result = registry.execute("file_write", {"path": str(tmp_path / ".env"), "content": "X=1"})
    assert not result.ok
    assert "secret" in result.error


def test_file_write_warns_about_embedded_secrets(tmp_path, registry):
    result = registry.execute(
        "file_write",
        {"path": str(tmp_path / "conf.py"), "content": 'KEY = "AKIAABCDEFGHIJKLMNOP"\n'},
    )
    assert result.ok
    assert "aws-access-key" in result.data["secrets"]


def test_write_requires_approval(tmp_path):
    registry = ToolRegistry(_context(tmp_path, approve=False)).register_defaults()
    result = registry.execute("file_write", {"path": str(tmp_path / "x.txt"), "content": "x\n"})
    assert not result.ok
    assert "not approved" in result.error
    assert not (tmp_path / "x.txt").exists()


def test_file_replace_requires_unique_match(tmp_path, registry):
    target = tmp_path / "app.py"
    target.write_text("x = 1\ny = 2\n", encoding="utf-8")

    ok = registry.execute("file_replace", {"path": str(target), "old": "x = 1", "new": "x = 9"})
    assert ok.ok
    assert "x = 9" in target.read_text(encoding="utf-8")

    duplicate = tmp_path / "dup.py"
    duplicate.write_text("a\na\n", encoding="utf-8")
    blocked = registry.execute("file_replace", {"path": str(duplicate), "old": "a", "new": "b"})
    assert not blocked.ok

    missing = registry.execute("file_replace", {"path": str(duplicate), "old": "zzz", "new": "b"})
    assert not missing.ok


def test_file_read_missing_file(tmp_path, registry):
    result = registry.execute("file_read", {"path": str(tmp_path / "nope.txt")})
    assert not result.ok


def test_file_read_returns_line_range(tmp_path, registry):
    target = tmp_path / "lines.txt"
    target.write_text("\n".join(f"line {i}" for i in range(1, 11)) + "\n", encoding="utf-8")
    result = registry.execute("file_read", {"path": str(target), "start_line": 3, "end_line": 5})
    assert result.ok
    assert "line 3" in result.output
    assert "line 10" not in result.output


def test_glob_and_code_search(tmp_path, registry):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "mod.py").write_text("def handler_one():\n    pass\n", encoding="utf-8")

    globbed = registry.execute("glob", {"pattern": "**/*.py"})
    assert globbed.ok and "mod.py" in globbed.output

    found = registry.execute("code_search", {"pattern": "def handler_"})
    assert found.ok and "handler_one" in found.output


def test_terminal_blocks_privilege_escalation(registry):
    result = registry.execute("terminal", {"command": "sudo rm -rf /"})
    assert not result.ok
    assert "blocked" in result.error


def test_terminal_blocks_secret_reads(registry):
    result = registry.execute("terminal", {"command": "cat .env"})
    assert not result.ok
    assert "blocked" in result.error


def test_terminal_runs_safe_command(tmp_path, registry):
    result = registry.execute("terminal", {"command": "echo hello-from-tool", "cwd": str(tmp_path)})
    assert result.ok, result.error
    assert "hello-from-tool" in result.output


def test_terminal_needs_approval_for_mutation(tmp_path):
    registry = ToolRegistry(_context(tmp_path, approve=False)).register_defaults()
    result = registry.execute("terminal", {"command": "mkdir newdir", "cwd": str(tmp_path)})
    assert not result.ok
    assert not (tmp_path / "newdir").exists()


def test_parse_pytest_summary_counts():
    from devai.tools.tests import parse_pytest_summary

    text = "..........\n3 failed, 17 passed, 1 skipped, 2 errors in 4.21s\n"
    counts = parse_pytest_summary(text)
    assert counts == {"passed": 17, "failed": 3, "errors": 2, "skipped": 1}
    assert parse_pytest_summary("..... [100%]\n") == {
        "passed": 0,
        "failed": 0,
        "errors": 0,
        "skipped": 0,
    }


def test_python_exec_needs_approval(tmp_path):
    registry = ToolRegistry(_context(tmp_path, approve=False)).register_defaults()
    result = registry.execute("python_exec", {"code": "print(1)"})
    assert not result.ok


def test_python_exec_runs_code_when_approved(tmp_path, registry):
    result = registry.execute("python_exec", {"code": "print(6 * 7)", "timeout": 30})
    assert result.ok, result.error
    assert "42" in result.output
