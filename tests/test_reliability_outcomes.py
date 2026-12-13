"""Honest outcomes: a run is never "done" unless a check really ran and passed."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from devai.agent.loop import CodingAgent
from devai.agent.workflow import CodingWorkflow
from devai.config import Settings
from devai.db.connection import open_db
from devai.llm.base import ChatMessage, GenerationResult
from devai.quality.checks import CheckResult, QualityReport
from devai.tools.base import ToolContext, ToolRegistry
from devai.tools.python_exec import PythonExecTool


def _report(*statuses: str) -> QualityReport:
    report = QualityReport(root="/tmp/project")
    report.checks = [CheckResult(f"check{index}", status) for index, status in enumerate(statuses)]
    return report


def test_all_skipped_is_ok_but_not_verified():
    report = _report("skipped", "unavailable")
    assert report.ok
    assert not report.ran
    assert not report.verified
    assert "NOT VERIFIED" in report.summary()


def test_one_pass_is_verified():
    report = _report("pass", "skipped", "unavailable")
    assert report.ran
    assert report.verified
    assert report.to_dict()["verified"] is True


def test_any_failure_is_not_verified():
    report = _report("pass", "fail")
    assert not report.ok
    assert not report.verified


def test_failure_wins_over_a_missing_check():
    check = CheckResult("syntax", "skipped")
    assert check.ok
    report = _report("skipped")
    assert report.verified is False


# --------------------------------------------------------------- workflow ----


@dataclass
class FakeProvider:
    replies: list[str]
    model: str = "fake"
    calls: int = 0
    seen: list[list[ChatMessage]] = field(default_factory=list)

    def is_running(self) -> bool:
        return True

    def list_models(self):
        return [{"name": self.model}]

    def unload(self, model=None) -> None:
        return None

    def chat(self, messages, *, model=None, options=None, on_token=None, fmt=None):
        self.seen.append(list(messages))
        index = min(self.calls, len(self.replies) - 1)
        self.calls += 1
        return GenerationResult(text=self.replies[index], model=self.model)


def _context(root, *, approve=True):
    settings = Settings(workspace_roots=str(root), data_dir=root / "data")
    settings.ensure_dirs()
    db_path = settings.data_path / "db" / "devai.db"
    open_db(db_path).close()
    from devai.security.audit import AuditLog
    from devai.security.backup import SnapshotManager
    from devai.security.policy import SecurityPolicy

    return ToolContext(
        settings=settings,
        policy=SecurityPolicy(settings, approver=lambda request: approve, base=root),
        audit=AuditLog(db_path),
        snapshots=SnapshotManager(settings.data_path / "snapshots", db_path=db_path),
        db_path=db_path,
        project_root=root,
    )


def _project(tmp_path, *, value=1, expected=2):
    (tmp_path / "app.py").write_text(f"VALUE = {value}\n", encoding="utf-8")
    (tmp_path / "test_app.py").write_text(
        "from app import VALUE\n\n\ndef test_value():\n"
        f"    assert VALUE == {expected}\n",
        encoding="utf-8",
    )
    return tmp_path


def _edit_reply(value: int) -> str:
    return json.dumps(
        {
            "summary": "update the value",
            "edits": [{"path": "app.py", "action": "write", "content": f"VALUE = {value}\n"}],
        }
    )


def test_workflow_reports_verification_failed_and_rolls_back(tmp_path):
    # The test expects 2, the edit writes 3: checks run and fail.
    _project(tmp_path)
    context = _context(tmp_path)
    provider = FakeProvider(["1. set VALUE to 3", _edit_reply(3)])
    workflow = CodingWorkflow(
        provider, context, settings=context.settings, max_repairs=0
    )

    report = workflow.run("set VALUE to 3")

    assert report.status == "failed"
    assert report.outcome == "verification_failed"
    assert report.ok is False
    assert report.verified is False
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    assert any(step.name == "rollback" and step.status == "ok" for step in report.steps)


def test_workflow_reports_no_changes_when_the_reply_is_not_a_plan(tmp_path):
    _project(tmp_path)
    context = _context(tmp_path)
    provider = FakeProvider(["I cannot do that."])
    workflow = CodingWorkflow(
        provider, context, settings=context.settings, max_repairs=0
    )

    report = workflow.run("set VALUE to 2")

    assert report.outcome == "no_changes"
    assert report.verified is False
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"


# ------------------------------------------------------------------ agent ----


def test_loop_reports_partially_completed_when_a_step_failed(tmp_path):
    settings = Settings(workspace_roots=str(tmp_path), data_dir=tmp_path / "data")
    settings.ensure_dirs()
    open_db(settings.data_path / "db" / "devai.db").close()
    context = ToolContext.build(
        settings=settings, approver=lambda request: True, project_root=tmp_path
    )
    registry = ToolRegistry(context).register_defaults()
    provider = FakeProvider(
        [
            json.dumps({"tool": "does_not_exist", "args": {}}),
            '{"final": "stopped"}',
        ]
    )
    agent = CodingAgent(
        provider, registry, settings=settings, project_root=tmp_path, max_steps=3
    )

    report = agent.run("use a broken tool")

    assert report.outcome == "partially_completed"
    assert report.verified is False
    assert report.failed_steps == 1
    assert report.to_dict()["outcome"] == "partially_completed"


# ------------------------------------------------------------- python_exec ----


def test_python_exec_leaves_no_snippet_behind(tmp_path):
    settings = Settings(workspace_roots=str(tmp_path), data_dir=tmp_path / "data")
    settings.ensure_dirs()
    context = ToolContext.build(
        settings=settings, approver=lambda request: True, project_root=tmp_path
    )
    tool = PythonExecTool(context)

    result = tool.run(code="print(6 * 7)", timeout=30)
    assert result.ok, result.error
    assert "42" in result.output

    cache = settings.data_path / "cache"
    assert list(cache.glob("snippet-*.py")) == []


def test_python_exec_timeout_still_removes_the_snippet(tmp_path):
    settings = Settings(workspace_roots=str(tmp_path), data_dir=tmp_path / "data")
    settings.ensure_dirs()
    context = ToolContext.build(
        settings=settings, approver=lambda request: True, project_root=tmp_path
    )
    tool = PythonExecTool(context)

    result = tool.run(code="import time\ntime.sleep(30)\n", timeout=1)
    assert not result.ok
    assert "timed out" in result.error

    cache = settings.data_path / "cache"
    assert list(cache.glob("snippet-*.py")) == []
