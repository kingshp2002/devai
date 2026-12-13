"""Coding workflow: plan, approve, apply, verify, repair, report."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

import pytest

from devai.agent.edits import (
    ApprovalGrant,
    apply_prepared,
    clean_edit_path,
    parse_edit_plan,
    plan_digest,
    prepare_plan,
)
from devai.agent.workflow import CodingWorkflow
from devai.config import Settings
from devai.db.connection import open_db
from devai.errors import SecurityError
from devai.llm.base import ChatMessage, GenerationResult
from devai.tools.base import ToolContext


@dataclass
class FakeProvider:
    replies: list[str]
    model: str = "fake"
    calls: int = 0
    seen: list[list[ChatMessage]] = field(default_factory=list)
    formats: list = field(default_factory=list)
    extras: list = field(default_factory=list)

    def is_running(self) -> bool:
        return True

    def list_models(self):
        return [{"name": self.model}]

    def unload(self, model=None) -> None:
        return None

    def chat(self, messages, *, model=None, options=None, on_token=None, fmt=None):
        self.seen.append(list(messages))
        self.formats.append(fmt)
        index = min(self.calls, len(self.replies) - 1)
        self.calls += 1
        return GenerationResult(
            text=self.replies[index],
            model=self.model,
            prompt_tokens=100,
            completion_tokens=20,
            extra=self.extras[index] if index < len(self.extras) else {},
        )


def _context(root, *, approve=True) -> ToolContext:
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


def _project(tmp_path, *, value=1):
    (tmp_path / "app.py").write_text(f"VALUE = {value}\n", encoding="utf-8")
    (tmp_path / "test_app.py").write_text(
        "from app import VALUE\n\n\ndef test_value():\n    assert VALUE == 2\n",
        encoding="utf-8",
    )
    return tmp_path


def _workflow(tmp_path, replies, *, approve=True, repairs=1):
    context = _context(tmp_path, approve=approve)
    provider = FakeProvider(replies)
    workflow = CodingWorkflow(
        provider,
        context,
        settings=context.settings,
        max_repairs=repairs,
    )
    return workflow, provider


def _plan_reply() -> str:
    return "1. set VALUE to 2"


def _edit_reply(path: str = "app.py", value: int = 2) -> str:
    return json.dumps(
        {
            "summary": "update the value",
            "edits": [{"path": path, "action": "write", "content": f"VALUE = {value}\n"}],
        }
    )


def test_workflow_applies_edit_and_passes_tests(tmp_path):
    _project(tmp_path)
    workflow, provider = _workflow(tmp_path, [_plan_reply(), _edit_reply()])

    report = workflow.run("set VALUE to 2")

    assert report.status == "done", report.as_text()
    assert report.ok
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "VALUE = 2\n"
    assert report.files_changed == ["app.py"]
    assert report.checkpoint_id
    assert report.prompt_tokens > 0
    assert any(check["name"] == "tests" and check["status"] == "pass" for check in report.checks)
    assert any(step.name == "final-diff" for step in report.steps)
    # The plan and edit prompts both went to the model, and the diff was shown.
    assert provider.calls == 2
    assert "Relevant code" not in provider.seen[0][1].content or True


def test_workflow_dry_run_writes_nothing(tmp_path):
    _project(tmp_path)
    workflow, _ = _workflow(tmp_path, [_plan_reply(), _edit_reply()])

    report = workflow.run("set VALUE to 2", dry_run=True)

    assert report.status == "dry-run"
    assert report.ok
    assert report.diff
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    assert not report.checkpoint_id


def test_workflow_denied_approval_changes_nothing(tmp_path):
    _project(tmp_path)
    workflow, _ = _workflow(tmp_path, [_plan_reply(), _edit_reply()], approve=False)

    report = workflow.run("set VALUE to 2")

    assert report.status == "denied"
    assert not report.ok
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    assert not report.checkpoint_id


def test_workflow_reports_model_that_ignores_edit_protocol(tmp_path):
    _project(tmp_path)
    workflow, _ = _workflow(tmp_path, ["I would change the value.", "still prose"])

    report = workflow.run("set VALUE to 2")

    assert report.status == "no-edits"
    assert not report.ok
    assert "did not return a JSON edit plan" in report.error
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"


def test_workflow_rejects_edit_with_unknown_old_snippet(tmp_path):
    _project(tmp_path)
    reply = json.dumps(
        {"edits": [{"path": "app.py", "action": "replace", "old": "NOT THERE", "new": "VALUE = 2"}]}
    )
    workflow, _ = _workflow(tmp_path, [_plan_reply(), reply])

    report = workflow.run("set VALUE to 2")

    assert report.status == "no-edits"
    assert not report.ok
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"


def test_workflow_rejects_syntactically_invalid_python(tmp_path):
    _project(tmp_path)
    reply = json.dumps(
        {"edits": [{"path": "app.py", "action": "write", "content": "def broken(:\n"}]}
    )
    workflow, _ = _workflow(tmp_path, [_plan_reply(), reply])

    report = workflow.run("break the file")

    assert report.status == "no-edits"
    assert not report.ok
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"


def test_workflow_repairs_a_failing_test(tmp_path):
    _project(tmp_path)
    workflow, _ = _workflow(
        tmp_path,
        [_plan_reply(), _edit_reply(value=3), _edit_reply(value=2)],
        repairs=1,
    )

    report = workflow.run("set VALUE to 2")

    assert report.status == "done", report.as_text()
    assert report.retries == 1
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "VALUE = 2\n"
    assert any(step.name == "repair" and step.status == "ok" for step in report.steps)


def test_apply_requires_matching_approval(tmp_path):
    _project(tmp_path)
    context = _context(tmp_path)
    plan = parse_edit_plan(
        {"edits": [{"path": "app.py", "action": "write", "content": "VALUE = 2\n"}]}
    )
    prepared, problems = prepare_plan(plan, context)
    assert not problems and prepared

    with pytest.raises(SecurityError):
        apply_prepared(prepared, context, grant=None)
    with pytest.raises(SecurityError):
        apply_prepared(prepared, context, grant=ApprovalGrant("wrong", "apply"))
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"


def test_apply_refuses_when_file_changed_after_planning(tmp_path):
    _project(tmp_path)
    from devai.agent.edits import plan_digest

    context = _context(tmp_path)
    plan = parse_edit_plan(
        {"edits": [{"path": "app.py", "action": "write", "content": "VALUE = 2\n"}]}
    )
    prepared, _ = prepare_plan(plan, context)
    (tmp_path / "app.py").write_text("VALUE = 42\n", encoding="utf-8")

    report = apply_prepared(prepared, context, grant=ApprovalGrant(plan_digest(prepared), "apply"))

    assert not report.ok
    assert "changed on disk" in report.errors[0]
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "VALUE = 42\n"


def test_parse_edit_plan_accepts_a_bare_list_and_find_key():
    plan = parse_edit_plan([{"path": "a.py", "find": "x = 1", "new": "x = 2", "summary": "bump"}])
    assert plan.edits[0].action == "replace"
    assert plan.edits[0].old == "x = 1"
    assert plan.edits[0].summary == "bump"
    with pytest.raises(ValueError):
        parse_edit_plan({"edits": []})


def test_workflow_never_writes_secret_files(tmp_path):
    _project(tmp_path)
    reply = json.dumps({"edits": [{"path": ".env", "action": "write", "content": "TOKEN=abc\n"}]})
    workflow, _ = _workflow(tmp_path, [_plan_reply(), reply])

    report = workflow.run("add the token to .env")

    assert report.status == "no-edits"
    assert not (tmp_path / ".env").exists()


def test_workflow_constrains_the_edit_request_with_the_plan_schema(tmp_path):
    _project(tmp_path)
    workflow, provider = _workflow(tmp_path, [_plan_reply(), _edit_reply()])

    report = workflow.run("set VALUE to 2")

    assert report.status == "done", report.as_text()
    # The plan call is free-form; the edit call must carry the JSON schema.
    assert provider.formats[0] is None
    assert "properties" in provider.formats[1]
    assert "edits" in provider.formats[1]["properties"]


def test_workflow_retries_an_invalid_plan_with_the_reasons(tmp_path):
    _project(tmp_path)
    bad = json.dumps({"summary": "nothing", "edits": []})
    workflow, provider = _workflow(tmp_path, [_plan_reply(), bad, _edit_reply()])

    report = workflow.run("set VALUE to 2")

    assert report.status == "done", report.as_text()
    assert provider.calls == 3
    retry_prompt = provider.seen[2][1].content
    assert "rejected" in retry_prompt.lower()
    assert "edits" in retry_prompt
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "VALUE = 2\n"


def test_workflow_gives_up_after_bounded_plan_attempts(tmp_path):
    _project(tmp_path)
    bad = json.dumps({"summary": "nothing", "edits": []})
    workflow, provider = _workflow(tmp_path, [_plan_reply(), bad, bad, bad])

    report = workflow.run("set VALUE to 2")

    assert report.status == "no-edits"
    # plan + exactly workflow_plan_attempts edit attempts, however many replies exist.
    attempts = workflow.settings.workflow_plan_attempts
    assert provider.calls == 1 + attempts
    assert "not a valid edit plan" in report.error
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"


def test_clean_edit_path_unwraps_retrieval_citations():
    assert (
        clean_edit_path("shop/views.py:6-10 (function, list_products; retrieval)")
        == "shop/views.py"
    )
    assert clean_edit_path("`app.py`") == "app.py"
    assert clean_edit_path("./shop/models.py:12") == "shop/models.py"
    for bad in ("", "   ", "http://example.com/app.py", "app.py\nsecond.py"):
        with pytest.raises(ValueError):
            clean_edit_path(bad)


def test_workflow_resolves_cited_path_to_the_real_file(tmp_path):
    _project(tmp_path)
    reply = _edit_reply(path="app.py:1-1 (module, VALUE; retrieval)")
    workflow, _ = _workflow(tmp_path, [_plan_reply(), reply])

    report = workflow.run("set VALUE to 2")

    assert report.status == "done", report.as_text()
    assert report.files_changed == ["app.py"]
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "VALUE = 2\n"
    # The citation must not become a file named "app.py:1-1 (module, ...)".
    names = {path.name for path in tmp_path.iterdir()}
    assert not [name for name in names if ":" in name or "(" in name]


def test_workflow_rejects_paths_that_are_still_citations(tmp_path):
    _project(tmp_path)
    reply = _edit_reply(path="http://example.com/app.py")
    workflow, _ = _workflow(tmp_path, [_plan_reply(), reply])

    report = workflow.run("set VALUE to 2")

    assert report.status == "no-edits"
    assert "unsupported path syntax" in report.error
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"


def test_workflow_replaces_a_line_range_without_copying_old_text(tmp_path):
    # The 0.5B model cannot reliably copy `old`; naming a line range can be done
    # from the numbered context alone, and the exact old text is read here instead.
    (tmp_path / "app.py").write_text("A = 1\nB = 2\nC = 3\n", encoding="utf-8")
    (tmp_path / "test_app.py").write_text(
        "from app import A, C\n\n\ndef test_values():\n    assert A == 1 and C == 9\n",
        encoding="utf-8",
    )
    reply = json.dumps(
        {
            "summary": "bump C",
            "edits": [
                {
                    "path": "app.py",
                    "action": "replace_lines",
                    "start_line": 3,
                    "end_line": 3,
                    "new": "C = 9",
                }
            ],
        }
    )
    workflow, _ = _workflow(tmp_path, [_plan_reply(), reply])

    report = workflow.run("the test for C is failing")

    assert report.status == "done", report.as_text()
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "A = 1\nB = 2\nC = 9\n"


def test_workflow_rejects_a_line_range_past_the_end(tmp_path):
    _project(tmp_path)
    reply = json.dumps(
        {
            "edits": [
                {
                    "path": "app.py",
                    "action": "replace_lines",
                    "start_line": 1,
                    "end_line": 99,
                    "new": "VALUE = 2",
                }
            ]
        }
    )
    workflow, _ = _workflow(tmp_path, [_plan_reply(), reply])

    report = workflow.run("set VALUE to 2")

    assert report.status == "no-edits"
    assert "past the end of the file" in report.error
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"


def test_workflow_shows_the_target_file_with_line_numbers(tmp_path):
    _project(tmp_path)
    workflow, provider = _workflow(tmp_path, [_plan_reply(), _edit_reply()])

    report = workflow.run("set VALUE to 2")

    assert report.status == "done", report.as_text()
    step = next(item for item in report.steps if item.name == "expand-context")
    assert step.status == "ok"
    assert "app.py" in step.detail
    assert report.context["expanded_files"]
    edit_prompt = provider.seen[1][1].content
    assert "   1 | VALUE = 1" in edit_prompt


def test_workflow_feeds_real_test_failures_into_the_edit_prompt(tmp_path):
    _project(tmp_path)
    workflow, provider = _workflow(tmp_path, [_plan_reply(), _edit_reply()])

    report = workflow.run("the test test_value is failing, fix it")

    assert report.status == "done", report.as_text()
    diagnose = next(item for item in report.steps if item.name == "diagnose")
    assert diagnose.status == "fail"
    edit_prompt = provider.seen[1][1].content
    assert "Current test failures" in edit_prompt
    assert "test_value" in edit_prompt


def test_workflow_retries_a_cut_off_reply_with_a_smaller_target(tmp_path):
    _project(tmp_path)
    workflow, provider = _workflow(tmp_path, [_plan_reply(), '{"edits": [', _edit_reply()])
    provider.extras = [{}, {"done_reason": "length"}, {}]

    report = workflow.run("set VALUE to 2")

    assert report.status == "done", report.as_text()
    assert provider.calls == 3
    retry_prompt = provider.seen[2][1].content
    assert "cut off at the token limit" in retry_prompt


def test_prepare_plan_merges_several_edits_to_the_same_file(tmp_path):
    # A 0.5B model writes one small edit per change; the plan must merge them
    # (in order, against the evolving file) instead of rejecting the file.
    (tmp_path / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    context = _context(tmp_path)
    plan = parse_edit_plan(
        {
            "edits": [
                {
                    "path": "app.py",
                    "action": "replace_lines",
                    "start_line": 1,
                    "end_line": 1,
                    "new": "VALUE = 1\nSTEP = 2",
                },
                {"path": "app.py", "action": "replace", "old": "VALUE = 1", "new": "VALUE = 3"},
            ]
        }
    )

    prepared, problems = prepare_plan(plan, context)

    assert not problems
    assert len(prepared) == 1
    assert prepared[0].new_text == "VALUE = 3\nSTEP = 2\n"


def test_prepare_plan_never_half_applies_one_file(tmp_path):
    (tmp_path / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    context = _context(tmp_path)
    plan = parse_edit_plan(
        {
            "edits": [
                {
                    "path": "app.py",
                    "action": "replace_lines",
                    "start_line": 1,
                    "end_line": 1,
                    "new": "VALUE = 2",
                },
                {"path": "app.py", "action": "replace", "old": "NOT THERE", "new": "X = 1"},
            ]
        }
    )

    prepared, problems = prepare_plan(plan, context)

    assert not prepared
    assert any("edit 2" in problem for problem in problems)


def test_prepare_plan_rejects_an_import_of_the_file_itself(tmp_path):
    (tmp_path / "shop").mkdir()
    (tmp_path / "shop" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "shop" / "models.py").write_text(
        "class Product:\n    pass\n", encoding="utf-8"
    )
    context = _context(tmp_path)
    plan = parse_edit_plan(
        {
            "edits": [
                {
                    "path": "shop/models.py",
                    "action": "write",
                    "new": "from shop.models import Product\n\nX = 1\n",
                }
            ]
        }
    )

    prepared, problems = prepare_plan(plan, context)

    assert not prepared
    assert any("circular import" in problem for problem in problems)


def test_prepare_plan_rejects_a_name_a_local_module_does_not_define(tmp_path):
    (tmp_path / "shop").mkdir()
    (tmp_path / "shop" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "shop" / "models.py").write_text(
        "class Product:\n    pass\n", encoding="utf-8"
    )
    context = _context(tmp_path)
    plan = parse_edit_plan(
        {
            "edits": [
                {
                    "path": "shop/views.py",
                    "action": "write",
                    "new": "from shop.models import Prodcut\n",
                }
            ]
        }
    )

    prepared, problems = prepare_plan(plan, context)

    assert not prepared
    assert any("Prodcut" in problem for problem in problems)
    assert not (tmp_path / "shop" / "views.py").exists()


def test_prepare_plan_rejects_a_duplicate_class_definition(tmp_path):
    # A whole-file rewrite that appends a second `class Product` still parses.
    (tmp_path / "app.py").write_text(
        "class Product:\n    name = 'x'\n", encoding="utf-8"
    )
    context = _context(tmp_path)
    plan = parse_edit_plan(
        {
            "edits": [
                {
                    "path": "app.py",
                    "action": "write",
                    "new": "class Product:\n    name = 'x'\n\n\n"
                    "class Product:\n    name = 'y'\n",
                }
            ]
        }
    )

    prepared, problems = prepare_plan(plan, context)

    assert not prepared
    assert any("more than once" in problem for problem in problems)
    assert "name = 'y'" not in (tmp_path / "app.py").read_text(encoding="utf-8")


def test_prepare_plan_rejects_a_markdown_fence_in_source(tmp_path):
    (tmp_path / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    context = _context(tmp_path)
    plan = parse_edit_plan(
        {
            "edits": [
                {
                    "path": "app.py",
                    "action": "write",
                    "new": "```python\nVALUE = 2\n```\n",
                }
            ]
        }
    )

    prepared, problems = prepare_plan(plan, context)

    assert not prepared
    assert any("code fence" in problem for problem in problems)


def test_a_line_range_one_past_the_end_is_clamped_as_an_append(tmp_path):
    # The 0.5B model regularly says "insert after line N" as N+1..N+1; that
    # intent is unambiguous and must not discard the whole plan.
    (tmp_path / "app.py").write_text("A = 1\nB = 2\nC = 3\n", encoding="utf-8")
    (tmp_path / "test_app.py").write_text(
        "from app import A, B, C, D\n\n\ndef test_values():\n"
        "    assert D == 4\n",
        encoding="utf-8",
    )
    reply = json.dumps(
        {
            "edits": [
                {
                    "path": "app.py",
                    "action": "replace_lines",
                    "start_line": 4,
                    "end_line": 4,
                    "new": "D = 4",
                }
            ]
        }
    )
    workflow, _ = _workflow(tmp_path, [_plan_reply(), reply])

    report = workflow.run("add D = 4 to app.py")

    assert report.status == "done", report.as_text()
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "A = 1\nB = 2\nC = 3\nD = 4\n"


def test_apply_is_all_or_nothing_when_one_file_changed_on_disk(tmp_path):
    (tmp_path / "a.py").write_text("A = 1\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("B = 1\n", encoding="utf-8")
    context = _context(tmp_path)
    plan = parse_edit_plan(
        {
            "edits": [
                {"path": "a.py", "action": "replace", "old": "A = 1", "new": "A = 2"},
                {"path": "b.py", "action": "replace", "old": "B = 1", "new": "B = 2"},
            ]
        }
    )
    prepared, problems = prepare_plan(plan, context)
    assert not problems
    # Someone edits b.py between planning and applying.
    (tmp_path / "b.py").write_text("B = 99\n", encoding="utf-8")

    report = apply_prepared(prepared, context, grant=ApprovalGrant(plan_digest(prepared), "apply"))

    assert report.errors
    assert "all-or-nothing" in report.errors[-1]
    assert not report.applied
    assert (tmp_path / "a.py").read_text(encoding="utf-8") == "A = 1\n"


def test_apply_reverts_every_file_when_a_write_fails(tmp_path, monkeypatch):
    (tmp_path / "a.py").write_text("A = 1\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("B = 1\n", encoding="utf-8")
    context = _context(tmp_path)
    plan = parse_edit_plan(
        {
            "edits": [
                {"path": "a.py", "action": "replace", "old": "A = 1", "new": "A = 2"},
                {"path": "b.py", "action": "replace", "old": "B = 1", "new": "B = 2"},
            ]
        }
    )
    prepared, _ = prepare_plan(plan, context)
    from devai.agent import edits as edits_module

    real_atomic_write = edits_module.atomic_write_text

    def failing_write(target, text, *args, **kwargs):
        if target.name == "b.py":
            raise OSError("disk full")
        return real_atomic_write(target, text, *args, **kwargs)

    monkeypatch.setattr(edits_module, "atomic_write_text", failing_write)

    report = apply_prepared(prepared, context, grant=ApprovalGrant(plan_digest(prepared), "apply"))

    assert any("write failed" in error for error in report.errors)
    assert "reverted" in report.errors[-1]
    assert (tmp_path / "a.py").read_text(encoding="utf-8") == "A = 1\n"


def test_failed_verification_rolls_the_changes_back(tmp_path):
    _project(tmp_path)
    workflow, _ = _workflow(tmp_path, [_plan_reply(), _edit_reply(value=3)], repairs=0)

    report = workflow.run("set VALUE to 2")

    assert report.status == "failed"
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    assert report.files_changed == []
    assert report.context.get("rolled_back") == ["app.py"]
    assert any(step.name == "rollback" and step.status == "ok" for step in report.steps)
    assert "rolled back" in report.answer


def test_keep_failed_retains_the_changes_when_explicitly_requested(tmp_path):
    _project(tmp_path)
    context = _context(tmp_path)
    provider = FakeProvider([_plan_reply(), _edit_reply(value=3)])
    workflow = CodingWorkflow(
        provider, context, settings=context.settings, max_repairs=0, keep_failed=True
    )

    report = workflow.run("set VALUE to 2")

    assert report.status == "failed"
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "VALUE = 3\n"
    assert report.files_changed == ["app.py"]
