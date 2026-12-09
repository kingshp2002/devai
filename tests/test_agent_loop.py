"""Agent loop with a scripted provider: no model, no network, deterministic."""

from __future__ import annotations

import json
from dataclasses import dataclass

from devai.agent.loop import CodingAgent
from devai.config import Settings
from devai.db.connection import open_db
from devai.llm.base import ChatMessage, GenerationResult
from devai.tools.base import ToolContext, ToolRegistry


@dataclass
class FakeProvider:
    """Returns one canned JSON action per call and records the conversation."""

    replies: list[str]
    model: str = "fake"
    calls: int = 0
    seen: list[list[ChatMessage]] | None = None

    def __post_init__(self):
        if self.seen is None:
            self.seen = []

    def is_running(self) -> bool:
        return True

    def list_models(self):
        return [{"name": self.model}]

    def unload(self, model=None) -> None:
        return None

    def chat(self, messages, *, model=None, options=None, on_token=None):
        self.seen.append(list(messages))
        index = min(self.calls, len(self.replies) - 1)
        text = self.replies[index]
        self.calls += 1
        return GenerationResult(text=text, model=self.model, completion_tokens=5)


def _agent(tmp_path, replies, *, max_steps=4):
    settings = Settings(workspace_roots=str(tmp_path), data_dir=tmp_path / "data")
    settings.ensure_dirs()
    open_db(settings.data_path / "db" / "devai.db").close()
    context = ToolContext.build(
        settings=settings, approver=lambda request: True, project_root=tmp_path
    )
    registry = ToolRegistry(context).register_defaults()
    provider = FakeProvider(replies)
    agent = CodingAgent(
        provider, registry, settings=settings, project_root=tmp_path, max_steps=max_steps
    )
    return agent, provider, context


def test_agent_runs_one_tool_then_answers(tmp_path):
    action = json.dumps({"thought": "look around", "tool": "list_dir", "args": {"path": "."}})
    agent, provider, context = _agent(tmp_path, [action, '{"final": "all good"}'])

    report = agent.run("what is in this project?")

    assert report.ok
    assert report.answer == "all good"
    assert len(report.steps) == 1
    assert report.steps[0].tool == "list_dir"
    assert report.steps[0].ok
    assert report.steps_used == 2
    # The tool result was fed back to the model.
    assert "TOOL RESULT" in provider.seen[-1][-1].content
    assert context.audit.recent(5)


def test_agent_accepts_fenced_json(tmp_path):
    reply = '```json\n{"tool": "list_dir", "args": {"path": "."}}\n```'
    agent, _, _ = _agent(tmp_path, [reply, '{"final": "ok"}'])
    report = agent.run("list files")
    assert report.steps[0].tool == "list_dir"


def test_agent_reports_unknown_tool_and_continues(tmp_path):
    reply = json.dumps({"tool": "does_not_exist", "args": {}})
    agent, _, _ = _agent(tmp_path, [reply, '{"final": "gave up"}'])
    report = agent.run("use a broken tool")
    assert report.steps[0].ok is False
    assert "unknown tool" in report.steps[0].observation
    assert report.answer == "gave up"


def test_agent_budget_exhaustion_is_reported(tmp_path):
    reply = json.dumps({"tool": "list_dir", "args": {"path": "."}})
    agent, _, _ = _agent(tmp_path, [reply], max_steps=2)
    report = agent.run("loop forever")
    assert report.ok is False
    assert "step budget exhausted" in report.error
    assert len(report.steps) == 2


def test_agent_accepts_plain_text_when_protocol_is_ignored(tmp_path):
    agent, _, _ = _agent(tmp_path, ["Just a plain sentence, no JSON."])
    report = agent.run("hello")
    assert report.ok
    assert report.answer.startswith("Just a plain sentence")


def test_agent_rejects_empty_task(tmp_path):
    agent, _, _ = _agent(tmp_path, ['{"final": "x"}'])
    report = agent.run("   ")
    assert report.ok is False
    assert report.error == "empty task"


def test_agent_writes_through_tool_and_audits(tmp_path):
    target = tmp_path / "notes.txt"
    reply = json.dumps({"tool": "file_write", "args": {"path": str(target), "content": "hello\n"}})
    agent, _, context = _agent(tmp_path, [reply, '{"final": "wrote notes"}'])
    report = agent.run("create notes.txt")

    assert report.ok
    assert target.read_text(encoding="utf-8") == "hello\n"
    events = context.audit.recent(10)
    assert any(event["tool"] == "file_write" and event["allowed"] for event in events)
