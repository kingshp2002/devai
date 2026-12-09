"""Provider-independent LLM contracts and parsing helpers."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


class LLMError(RuntimeError):
    """Base error for every LLM failure."""


class StructuredOutputError(LLMError):
    """The model did not return the JSON object we asked for."""


@dataclass(slots=True)
class ChatMessage:
    """One turn of a conversation."""

    role: str  # "system" | "user" | "assistant" | "tool"
    content: str

    def as_dict(self) -> dict[str, str]:
        return {"role": self.role, "content": self.content}


@dataclass(slots=True)
class GenerationResult:
    """Everything DevAI needs to know about one generation."""

    text: str
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_duration_ns: int = 0
    load_duration_ns: int = 0
    eval_duration_ns: int = 0
    ttft_seconds: float | None = None
    wall_seconds: float = 0.0
    attempts: int = 1
    extra: dict[str, object] = field(default_factory=dict)

    @property
    def tokens_per_second(self) -> float:
        """Decode speed, computed from Ollama's own eval timing."""
        if not self.eval_duration_ns or not self.completion_tokens:
            return 0.0
        return self.completion_tokens / (self.eval_duration_ns / 1e9)

    @property
    def load_seconds(self) -> float:
        return self.load_duration_ns / 1e9

    def metrics(self) -> dict[str, object]:
        """Flat dict for logs, reports and the CLI status line."""
        return {
            "model": self.model,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "tokens_per_second": round(self.tokens_per_second, 2),
            "ttft_seconds": round(self.ttft_seconds, 2) if self.ttft_seconds else None,
            "wall_seconds": round(self.wall_seconds, 2),
            "load_seconds": round(self.load_seconds, 2),
            "attempts": self.attempts,
        }


class ToolSpecLike(Protocol):  # pragma: no cover - typing helper
    name: str
    description: str


@runtime_checkable
class LLMProvider(Protocol):
    """Minimal surface every model backend must implement."""

    def is_running(self) -> bool: ...

    def list_models(self) -> list[dict[str, Any]]: ...

    def chat(
        self,
        messages: Sequence[ChatMessage],
        *,
        model: str | None = None,
        options: dict[str, Any] | None = None,
        on_token: Callable[[str], None] | None = None,
        # JSON Schema (or "json") for grammar-constrained decoding.
        fmt: str | dict[str, Any] | None = None,
    ) -> GenerationResult: ...

    def unload(self, model: str | None = None) -> None: ...


# ------------------------------------------------------------ JSON output ----
_FENCE_RE = re.compile(r"```(?:json|JSON)?\s*(.*?)```", re.DOTALL)


def extract_json(text: str) -> Any:
    """Best-effort extraction of the first JSON value in a model reply.

    Small local models wrap JSON in prose or fences even when told not to, so
    we try: whole text, fenced block, then the first balanced ``{...}``/``[...]``.
    Raises :class:`StructuredOutputError` when nothing parses.
    """
    candidates: list[str] = []
    stripped = text.strip()
    if stripped:
        candidates.append(stripped)
    candidates.extend(match.strip() for match in _FENCE_RE.findall(text))
    balanced = _first_balanced(text)
    if balanced:
        candidates.append(balanced)

    for candidate in candidates:
        if not candidate:
            continue
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            continue
    raise StructuredOutputError(f"no JSON object in model reply: {text[:200]!r}")


def _first_balanced(text: str) -> str | None:
    start = min((i for i in (text.find("{"), text.find("[")) if i >= 0), default=-1)
    if start < 0:
        return None
    opening = text[start]
    closing = "}" if opening == "{" else "]"
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == opening:
            depth += 1
        elif char == closing:
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    return None


def strip_code_fence(text: str) -> str:
    """Return the contents of the first fenced block, else the text unchanged."""
    matches = _FENCE_RE.findall(text)
    return matches[0].strip() if matches else text.strip()
