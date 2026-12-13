"""Shell gate: one plain command, validated and executed as the same argv.

The point of these tests is the invariant behind the fix: what the policy
classifies is exactly what runs.  There is no shell, so operators, substitutions
and executable paths are refused instead of being reinterpreted at run time.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

from devai.config import Settings
from devai.security.policy import SecurityPolicy, auto_deny, split_command
from devai.tools.base import ToolContext
from devai.tools.shell import TerminalExecutorTool, run_command


@pytest.fixture()
def settings(tmp_path):
    settings = Settings(workspace_roots=str(tmp_path), data_dir=tmp_path / "data")
    settings.ensure_dirs()
    return settings


@pytest.fixture()
def policy(settings, tmp_path):
    return SecurityPolicy(settings, approver=auto_deny, base=tmp_path)


@pytest.fixture()
def context(settings, tmp_path):
    return ToolContext.build(
        settings=settings, approver=lambda request: True, project_root=tmp_path
    )


@pytest.mark.parametrize(
    "command",
    [
        "ls; rm -rf build",
        "ls && rm -rf build",
        "ls || rm -rf build",
        "echo hi > out.txt",
        "echo hi >> out.txt",
        "ls | sh",
        "cat <<EOF",
        "echo `whoami`",
        "echo $(cat .env)",
        "echo ${HOME}",
        "ls\nrm -rf build",
        "ls\rrm -rf build",
        "ls (x)",
        "echo 'unterminated",
        'echo "unterminated',
        "/bin/ls -la",
        "/tmp/evil/ls -la",
        "./run.sh",
        "~/bin/ls",
        "FOO=1 ls",
    ],
)
def test_blocked_shell_syntax(policy, command):
    risk = policy.validate_command(command)
    assert risk.level == "blocked", command
    assert risk.reason
    assert risk.argv is None or risk.level == "blocked"


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf build",
        "pip install requests",
        "git push origin main",
        "git commit -m 'fix bug'",
        "python -c 'print(1)'",
        "chmod 777 run.sh",
    ],
)
def test_mutations_need_approval(policy, command):
    risk = policy.validate_command(command)
    assert risk.level == "approval"
    assert risk.argv


@pytest.mark.parametrize(
    "command",
    ["ls -la", "git status", "grep -rn def src", "python -m pytest -q", "ruff check src"],
)
def test_read_only_commands_are_safe_and_carry_argv(policy, command):
    risk = policy.validate_command(command)
    assert risk.safe
    assert risk.argv == tuple(split_command(command))


def test_quoted_arguments_stay_one_argument(policy):
    risk = policy.validate_command('grep -rn "def foo" src')
    assert risk.safe
    assert "def foo" in risk.argv
    assert risk.command_line == "grep -rn 'def foo' src"


def test_redirection_inside_quotes_is_just_text(policy):
    # The scanner skips quoted regions, but a quoted operator is not executed
    # by a shell either, so a plain argument containing ">" is allowed.
    risk = policy.validate_command("grep -rn 'a > b' src")
    assert risk.safe
    assert "a > b" in risk.argv


def test_run_command_does_not_use_a_shell(tmp_path):
    code, stdout, stderr, timed_out = run_command("echo hi", cwd=tmp_path, timeout=10)
    assert code == 0
    assert stdout.strip() == "hi"
    assert not timed_out
    # A shell would expand this; the parser refuses it instead.
    with pytest.raises(ValueError):
        run_command("echo $(whoami)", cwd=tmp_path, timeout=10)
    with pytest.raises(ValueError):
        run_command("echo hi; whoami", cwd=tmp_path, timeout=10)


def test_run_command_kills_the_group_on_timeout(tmp_path):
    started = time.monotonic()
    code, _stdout, stderr, timed_out = run_command(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        cwd=tmp_path,
        timeout=1,
    )
    elapsed = time.monotonic() - started
    assert timed_out
    assert "timed out" in stderr
    assert code != 0
    assert elapsed < 15


def test_terminal_tool_blocks_shell_syntax(context, tmp_path):
    tool = TerminalExecutorTool(context)
    result = tool.run(command="ls | sh")
    assert not result.ok
    assert "blocked" in result.error


def test_terminal_tool_runs_one_safe_command(context, tmp_path):
    tool = TerminalExecutorTool(context)
    result = tool.run(command="echo hello")
    assert result.ok, result.error
    assert "hello" in result.output


def test_terminal_tool_rejects_executable_path(context):
    tool = TerminalExecutorTool(context)
    result = tool.run(command=f"{Path(sys.executable)} -V")
    assert not result.ok
    assert "executable paths" in result.error
