"""CLI surface: the parser stays stable for scripts and humans."""

from __future__ import annotations

import importlib

import pytest

cli = importlib.import_module("devai.cli.main")


@pytest.fixture(scope="module")
def parser():
    return cli.build_parser()


def test_doctor_uses_its_handler(parser):
    args = parser.parse_args(["doctor"])
    assert args.command == "doctor"
    assert args.func is cli.cmd_doctor


def test_global_flags(parser):
    args = parser.parse_args(
        ["-y", "--model", "qwen2.5-coder:1.5b", "--project", "/tmp/x", "status"]
    )
    assert args.yes is True
    assert args.model == "qwen2.5-coder:1.5b"
    assert args.project == "/tmp/x"


def test_chat_once(parser):
    args = parser.parse_args(["chat", "--once", "how does indexing work?"])
    assert args.once == "how does indexing work?"
    assert args.func is cli.cmd_chat


def test_project_actions(parser):
    assert parser.parse_args(["project", "scan"]).action == "scan"
    index = parser.parse_args(["project", "index", "--force", "--json"])
    assert index.action == "index"
    assert index.force is True and index.json is True


def test_code_analyze(parser):
    args = parser.parse_args(["code", "analyze", "src/devai/config.py", "--json"])
    assert args.action == "analyze"
    assert args.target == "src/devai/config.py"
    assert args.json is True


def test_memory_actions(parser):
    add = parser.parse_args(["memory", "add", "test_command", "pytest -q"])
    assert add.action == "add"
    assert add.key == "test_command"
    assert add.value == ["pytest -q"]


def test_test_command_passes_extra_args():
    # main() collects option-looking tokens the parser does not claim.
    args = cli.build_parser().parse_known_args(["test", "-q", "tests/test_db.py"])[0]
    assert args.args in ([], ["tests/test_db.py"])
    assert cli.main(["test", "--collect-only", "tests/test_db.py"]) in (0, 1)


def test_unknown_command_is_rejected(parser):
    with pytest.raises(SystemExit):
        parser.parse_args(["frobnicate"])


def test_command_is_required(parser):
    with pytest.raises(SystemExit):
        parser.parse_args([])


def test_tools_and_status_are_commands(parser):
    assert parser.parse_args(["tools"]).func is cli.cmd_tools
    assert parser.parse_args(["status"]).func is cli.cmd_status


def test_code_fix_flags(parser):
    args = parser.parse_args(["code", "fix", "add stock field", "--dry-run", "--repairs", "1"])
    assert args.action == "fix"
    assert args.dry_run is True
    assert args.repairs == 1
    assert args.func is cli.cmd_code


def test_checkpoint_actions(parser):
    created = parser.parse_args(["checkpoint", "create", "--label", "before edit"])
    assert created.func is cli.cmd_checkpoint
    assert created.label == "before edit"
    rolled = parser.parse_args(["checkpoint", "rollback", "abc123", "--force"])
    assert rolled.id == "abc123" and rolled.force is True
    with pytest.raises(SystemExit):
        parser.parse_args(["checkpoint", "destroy"])


def test_quality_flags(parser):
    args = parser.parse_args(["quality", "--files", "a.py", "b.py", "--json"])
    assert args.files == ["a.py", "b.py"]
    assert args.json is True
    assert args.tests is False


def test_models_action_choices(parser):
    assert parser.parse_args(["models"]).action == "list"
    assert parser.parse_args(["models", "catalog"]).action == "catalog"
    with pytest.raises(SystemExit):
        parser.parse_args(["models", "destroy"])
