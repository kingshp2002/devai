"""The agent loop: understand -> inspect -> retrieve -> act -> verify -> report.

The loop is deliberately boring and bounded:

* one JSON action per model turn,
* every action goes through :class:`ToolRegistry` (audit + permissions),
* a hard step budget and a hard write budget,
* any failure is fed back to the model instead of crashing the run.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from devai.agent.prompts import agent_system, task_message
from devai.config import Settings, get_settings
from devai.errors import DevAIError
from devai.llm.base import (
    ChatMessage,
    GenerationResult,
    LLMProvider,
    StructuredOutputError,
    extract_json,
)
from devai.memory.store import MemoryStore
from devai.project.scanner import scan_project
from devai.rag.retriever import Retriever
from devai.tools.base import ToolRegistry, ToolResult
from devai.utils.tokens import truncate_to_tokens

logger = logging.getLogger("devai.agent")

#: Tools that can change the repository; capped per run.
WRITE_TOOLS = frozenset({"file_write", "file_replace", "python_exec", "format_code"})
MAX_WRITES = 12


@dataclass(slots=True)
class AgentStep:
    index: int
    thought: str = ""
    tool: str = ""
    args: dict[str, Any] = field(default_factory=dict)
    ok: bool = True
    observation: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class AgentReport:
    task: str
    answer: str = ""
    ok: bool = True
    error: str = ""
    steps: list[AgentStep] = field(default_factory=list)
    citations: list[str] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    steps_used: int = 0
    #: What the run actually achieved.  The agent loop never verifies code, so
    #: "completed" only ever means "a final answer was produced".
    outcome: str = ""
    #: True only when a verification step really ran; the loop has none.
    verified: bool = False

    @property
    def failed_steps(self) -> int:
        return sum(1 for step in self.steps if not step.ok)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task": self.task,
            "answer": self.answer,
            "ok": self.ok,
            "outcome": self.outcome,
            "verified": self.verified,
            "failed_steps": self.failed_steps,
            "error": self.error,
            "steps": [step.to_dict() for step in self.steps],
            "citations": self.citations,
            "metrics": self.metrics,
            "steps_used": self.steps_used,
        }


EventCallback = Callable[[str, dict[str, Any]], None]


class CodingAgent:
    """Bounded plan/act loop on top of any :class:`LLMProvider`."""

    def __init__(
        self,
        provider: LLMProvider,
        registry: ToolRegistry,
        *,
        retriever: Retriever | None = None,
        memory: MemoryStore | None = None,
        settings: Settings | None = None,
        project_root: Path | None = None,
        model: str | None = None,
        max_steps: int | None = None,
        on_event: EventCallback | None = None,
    ) -> None:
        self.provider = provider
        self.registry = registry
        self.retriever = retriever
        self.memory = memory
        self.settings = settings or get_settings()
        self.project_root = (project_root or registry.context.project_root).resolve()
        self.model = model
        self.max_steps = max_steps or self.settings.agent_max_steps
        self.on_event = on_event

    # --- public -----------------------------------------------------------
    def run(self, task: str) -> AgentReport:
        task = task.strip()
        report = AgentReport(task=task)
        if not task:
            report.ok = False
            report.error = "empty task"
            return report

        summary, context, facts = self._gather_context(task)
        messages: list[ChatMessage] = [
            ChatMessage(
                "system", agent_system(str(self.project_root), self.registry.prompt_help())
            ),
            ChatMessage("user", task_message(task, context=context, memory=facts, summary=summary)),
        ]
        self._emit("start", {"task": task, "project": str(self.project_root)})

        writes = 0
        last_result: GenerationResult | None = None
        for step_index in range(1, self.max_steps + 1):
            try:
                result = self.provider.chat(messages, model=self.model)
            except DevAIError as exc:
                report.ok = False
                report.error = str(exc)
                break
            last_result = result
            messages.append(ChatMessage("assistant", result.text))

            try:
                action = self._parse_action(result.text)
            except StructuredOutputError:
                # A small model that ignores the protocol still produced an
                # answer; accept it rather than wasting another generation.
                report.answer = truncate_to_tokens(result.text.strip(), 900)
                report.steps_used = step_index
                break

            thought = str(action.get("thought", ""))[:400]
            if "final" in action:
                final = action.get("final")
                report.answer = (
                    final if isinstance(final, str) else json.dumps(final, ensure_ascii=False)
                )
                report.steps_used = step_index
                break
            if "tool" not in action:
                report.answer = truncate_to_tokens(result.text.strip(), 900)
                report.steps_used = step_index
                break

            tool_name = str(action.get("tool", ""))
            raw_args = action.get("args") or action.get("arguments") or {}
            args = raw_args if isinstance(raw_args, dict) else {}
            step = AgentStep(index=step_index, thought=thought, tool=tool_name, args=args)

            if tool_name in WRITE_TOOLS:
                writes += 1
                if writes > MAX_WRITES:
                    step.ok = False
                    step.observation = f"write budget exceeded ({MAX_WRITES} changes)"
                    report.steps.append(step)
                    self._emit("step", step.to_dict())
                    break

            tool_result = self.registry.execute(tool_name, args)
            step.ok = tool_result.ok
            step.observation = tool_result.as_text(max_chars=2500)
            report.steps.append(step)
            self._emit("step", step.to_dict())

            messages.append(
                ChatMessage(
                    "user",
                    f"TOOL RESULT ({tool_name}, ok={tool_result.ok}):\n{step.observation}\n\n"
                    "Reply with the next JSON object.",
                )
            )
            report.steps_used = step_index
        else:
            report.ok = False
            report.error = f"step budget exhausted ({self.max_steps}) without a final answer"
            report.answer = self._fallback_answer(report)

        if last_result is not None:
            report.metrics = last_result.metrics()
        report.citations = self._citations(report)
        # A generated answer is not a successful task: an answer that ended with
        # failed tool calls is reported as partial, and an answer produced after
        # an error stays an error.
        if not report.ok:
            report.outcome = report.outcome or "execution_error"
        elif report.failed_steps:
            report.outcome = "partially_completed"
        else:
            report.outcome = "completed"
        self._emit("done", report.to_dict())
        return report

    # --- helpers ----------------------------------------------------------
    def _parse_action(self, text: str) -> dict[str, Any]:
        data = extract_json(text)
        if not isinstance(data, dict):
            raise StructuredOutputError("model did not return a JSON object")
        if "action" in data and isinstance(data["action"], dict):
            merged = dict(data["action"])
            merged.setdefault("thought", data.get("thought", ""))
            return merged
        return data

    def _gather_context(self, task: str) -> tuple[str, str, str]:
        summary = ""
        try:
            profile = scan_project(self.project_root, include_tree=False)
            summary = (
                f"{profile.name}; languages: {', '.join(profile.languages) or 'unknown'}; "
                f"frameworks: {', '.join(profile.frameworks) or 'none'}; "
                f"entry points: {', '.join(profile.entry_points) or 'none'}; "
                f"tests: {profile.stats.get('tests', 0)}"
            )
        except (OSError, ValueError) as exc:
            logger.debug("scan failed: %s", exc)

        context = ""
        if self.retriever is not None:
            try:
                context, _ = self.retriever.context_block(task, limit=4, max_tokens=1200)
            except Exception as exc:  # retrieval must never block the agent
                logger.warning("retrieval failed: %s", exc)

        facts = ""
        if self.memory is not None:
            try:
                key = str(self.project_root)
                facts = self.memory.project.as_prompt(key)
                notes = self.memory.knowledge.search(task, limit=2)
                if notes:
                    facts += "\n" + "\n".join(
                        f"- {n['topic']}: {n['content'][:300]}" for n in notes
                    )
            except Exception as exc:
                logger.warning("memory read failed: %s", exc)
        return summary, context, facts

    def _citations(self, report: AgentReport) -> list[str]:
        found: list[str] = []
        for step in report.steps:
            for token in step.observation.split():
                if ":" in token and "/" in token:
                    cleaned = token.strip("(),'\"")
                    if cleaned not in found and any(
                        cleaned.endswith(ext) or ":" in cleaned.split("/")[-1]
                        for ext in (".py", ".js", ".ts", ".md", ".toml", ".json")
                    ):
                        found.append(cleaned)
        return found[:20]

    def _fallback_answer(self, report: AgentReport) -> str:
        if not report.steps:
            return ""
        last = report.steps[-1]
        return (
            f"Stopped after {len(report.steps)} steps. "
            f"Last action: {last.tool}. {last.observation[:500]}"
        )

    def _emit(self, kind: str, payload: dict[str, Any]) -> None:
        if self.on_event is not None:
            try:
                self.on_event(kind, payload)
            except Exception:  # pragma: no cover - UI callbacks must not break logic
                logger.debug("event callback failed", exc_info=True)


def format_steps(steps: Sequence[AgentStep]) -> str:
    lines = []
    for step in steps:
        status = "ok" if step.ok else "FAIL"
        args = json.dumps(step.args, ensure_ascii=False)[:160]
        lines.append(f"{step.index}. [{status}] {step.tool} {args}")
        if step.thought:
            lines.append(f"   thought: {step.thought}")
        first = step.observation.strip().splitlines()[:3]
        lines.extend(f"   {line[:160]}" for line in first)
    return "\n".join(lines)


def prompt_answer(
    provider: LLMProvider, *, system: str, user: str, model: str | None = None
) -> str:
    """Single-shot helper used by ``devai code analyze``."""
    result = provider.chat(
        [ChatMessage("system", system), ChatMessage("user", user)],
        model=model,
    )
    return result.text.strip()


def tool_result_to_prompt(result: ToolResult) -> str:  # pragma: no cover - convenience
    return result.as_text()
