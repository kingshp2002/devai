"""Client for a local Ollama server.

Only the endpoints DevAI needs are implemented: version, tags, chat (streaming,
with retries and optional JSON mode), embed, pull and unload.  Streaming is
always on internally because it gives time-to-first-token, live CLI output and
exact decode timing.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable, Sequence
from typing import Any

import httpx

from devai.config import Settings, get_settings
from devai.llm.base import (
    ChatMessage,
    GenerationResult,
    LLMError,
    StructuredOutputError,
    extract_json,
)

logger = logging.getLogger("devai.llm")

#: Statuses worth retrying: the server is up but momentarily unable.
RETRY_STATUS = frozenset({429, 500, 502, 503, 504})


class OllamaError(LLMError):
    """The server answered but rejected/completed the request with an error."""


class OllamaNotRunningError(OllamaError):
    """No Ollama server is listening on the configured host."""


class OllamaTimeoutError(OllamaError):
    """The request exceeded ``DEVAI_REQUEST_TIMEOUT``."""


def parse_stream_line(line: str | bytes) -> dict[str, Any] | None:
    """Decode one NDJSON line from Ollama, or ``None`` for a blank line."""
    if isinstance(line, bytes):
        line = line.decode("utf-8", errors="replace")
    line = line.strip()
    if not line:
        return None
    try:
        data = json.loads(line)
    except json.JSONDecodeError as exc:
        raise OllamaError(f"Invalid JSON from Ollama: {line[:120]!r}") from exc
    if not isinstance(data, dict):
        raise OllamaError(f"Unexpected payload from Ollama: {line[:120]!r}")
    return data


class OllamaClient:
    """Synchronous Ollama client.

    The CLI is synchronous; the agent loop calls it from one thread on purpose
    so a single model instance is never asked for two generations at once.
    """

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        client: httpx.Client | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._owns_client = client is None
        self._client = client or httpx.Client(
            base_url=self.settings.ollama_host.rstrip("/"),
            timeout=self._stream_timeout(),
        )
        self._version: str | None = None

    def _stream_timeout(self) -> httpx.Timeout:
        """Per-phase timeouts for a stream.

        ``read`` bounds the silence between two chunks, so a hung generation is
        aborted instead of blocking forever; the overall wall-clock limit is
        enforced separately in :meth:`_chat_once`.
        """
        return httpx.Timeout(
            connect=5.0,
            read=self.settings.stream_idle_timeout,
            write=60.0,
            pool=10.0,
        )

    # --- lifecycle --------------------------------------------------------
    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> OllamaClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _sleep(self, attempt: int) -> None:
        delay = min(8.0, self.settings.retry_backoff * (2 ** (attempt - 1)))
        time.sleep(delay)

    # --- introspection ----------------------------------------------------
    def version(self, *, cached: bool = False) -> str:
        if cached and self._version is not None:
            return self._version
        try:
            response = self._client.get("/api/version", timeout=5.0)
            response.raise_for_status()
        except httpx.TimeoutException as exc:
            raise OllamaTimeoutError(
                f"Ollama at {self.settings.ollama_host} timed out on /api/version"
            ) from exc
        except httpx.HTTPError as exc:
            raise OllamaNotRunningError(
                f"Cannot reach Ollama at {self.settings.ollama_host}. "
                "Start it with: scripts/ollama_serve.sh"
            ) from exc
        self._version = str(response.json().get("version", "unknown"))
        return self._version

    def supports_json_schema(self) -> bool:
        """Does this server accept a JSON Schema in ``format``?

        Structured outputs (``format`` as an object) need Ollama 0.5 or newer.
        An unreadable version is treated as "no", so the caller falls back to
        ``format: \"json\"`` instead of assuming a capability that may not exist.
        """
        try:
            raw = self.version(cached=True)
        except LLMError:
            return False
        match = re.match(r"(\d+)\.(\d+)", raw)
        if match is None:
            return False
        major, minor = int(match.group(1)), int(match.group(2))
        return (major, minor) >= (0, 5)

    def is_running(self) -> bool:
        try:
            self.version()
        except LLMError:
            return False
        return True

    def list_models(self) -> list[dict[str, Any]]:
        try:
            response = self._client.get("/api/tags", timeout=10.0)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise OllamaNotRunningError("Ollama is not reachable (/api/tags)") from exc
        return list(response.json().get("models", []))

    def model_names(self) -> list[str]:
        return [str(m.get("name", "")) for m in self.list_models() if m.get("name")]

    def has_model(self, name: str) -> bool:
        wanted = normalize_model_name(name)
        return any(normalize_model_name(existing) == wanted for existing in self.model_names())

    def running_models(self) -> list[dict[str, Any]]:
        """Models currently resident in RAM (``keep_alive`` window)."""
        try:
            response = self._client.get("/api/ps", timeout=5.0)
            response.raise_for_status()
        except httpx.HTTPError:
            return []
        return list(response.json().get("models", []))

    # --- model management -------------------------------------------------
    def pull(self, name: str, *, progress: Callable[[str], None] | None = None) -> None:
        """Download a model, streaming progress lines. Safe to re-run (idempotent)."""
        payload = {"model": name, "stream": True}
        try:
            with self._client.stream(
                "POST", "/api/pull", json=payload, timeout=self._stream_timeout()
            ) as response:
                response.raise_for_status()
                for line in response.iter_lines():
                    data = parse_stream_line(line)
                    if data is None:
                        continue
                    if data.get("error"):
                        raise OllamaError(str(data["error"]))
                    if progress is not None and data.get("status"):
                        progress(f"{data['status']} {data.get('percent', '')}".strip())
        except httpx.ConnectError as exc:
            raise OllamaNotRunningError("Ollama is not reachable (pull)") from exc

    def unload(self, model: str | None = None) -> None:
        """Evict a model from RAM immediately (keep_alive=0)."""
        payload = {"model": model or self.settings.model, "keep_alive": 0}
        try:
            self._client.post("/api/generate", json=payload, timeout=30.0)
        except httpx.HTTPError as exc:  # pragma: no cover - best effort
            raise OllamaError(f"Failed to unload {payload['model']}: {exc}") from exc

    # --- generation -------------------------------------------------------
    def chat(
        self,
        messages: Sequence[ChatMessage],
        *,
        model: str | None = None,
        options: dict[str, Any] | None = None,
        on_token: Callable[[str], None] | None = None,
        keep_alive: str | None = None,
        fmt: str | dict[str, Any] | None = None,
        tools: Sequence[dict[str, Any]] | None = None,
    ) -> GenerationResult:
        """Stream one chat completion.

        Retries only transport-level failures (connect/read/timeout and 5xx):
        retrying a rejected payload or a user cancel would waste minutes.
        """
        model = model or self.settings.model
        merged_options = {**self.settings.generate_options, **(options or {})}
        payload: dict[str, Any] = {
            "model": model,
            "messages": [m.as_dict() if isinstance(m, ChatMessage) else m for m in messages],
            "stream": True,
            "options": merged_options,
            "keep_alive": keep_alive or self.settings.keep_alive,
        }
        if fmt is not None:
            if isinstance(fmt, dict) and not self.supports_json_schema():
                # Never assume a capability: older servers only know "json" mode,
                # and a schema they ignore would silently unconstrain the model.
                logger.warning(
                    "Ollama %s does not support JSON Schema format; using plain json mode",
                    self._version or "version unknown",
                )
                fmt = "json"
            payload["format"] = fmt
        if tools:
            payload["tools"] = list(tools)

        last_error: Exception | None = None
        for attempt in range(1, self.settings.max_retries + 2):
            # Tokens already shown to the caller cannot be taken back, so a stream
            # that breaks after output starts is not retried (it would duplicate
            # the text the user already saw).
            emitted = {"chars": 0}

            def _counted(text: str, _emitted: dict[str, int] = emitted) -> None:
                _emitted["chars"] += len(text)
                if on_token is not None:
                    on_token(text)

            try:
                result = self._chat_once(
                    payload,
                    model=model,
                    on_token=_counted if on_token is not None else None,
                    requested_options=merged_options,
                )
                result.attempts = attempt
                return result
            except OllamaNotRunningError:
                raise
            except OllamaTimeoutError:
                raise
            except OllamaError as exc:
                last_error = exc
                if emitted["chars"]:
                    raise OllamaError(
                        f"stream interrupted after {emitted['chars']} characters; "
                        f"not retried to avoid duplicate output ({exc})"
                    ) from exc
                if not _is_transient(exc) or attempt > self.settings.max_retries:
                    raise
                logger.warning("transient LLM failure (attempt %d): %s", attempt, exc)
                self._sleep(attempt)

        raise OllamaError(f"generation failed after retries: {last_error}")

    def _chat_once(
        self,
        payload: dict[str, Any],
        *,
        model: str,
        on_token: Callable[[str], None] | None,
        requested_options: dict[str, Any],
    ) -> GenerationResult:
        pieces: list[str] = []
        stats: dict[str, Any] = {}
        ttft: float | None = None
        started = time.perf_counter()
        deadline = started + self.settings.request_timeout

        try:
            with self._client.stream(
                "POST", "/api/chat", json=payload, timeout=self._stream_timeout()
            ) as response:
                if response.status_code >= 400:
                    body = b"".join(response.iter_bytes()).decode("utf-8", "replace")
                    raise OllamaError(f"Ollama HTTP {response.status_code}: {body[:300]}")
                for line in response.iter_lines():
                    if time.perf_counter() > deadline:
                        raise OllamaTimeoutError(
                            f"generation exceeded {self.settings.request_timeout:.0f}s; "
                            "the stream was closed"
                        )
                    data = parse_stream_line(line)
                    if data is None:
                        continue
                    if data.get("error"):
                        raise OllamaError(str(data["error"]))
                    content = (data.get("message") or {}).get("content") or ""
                    if content:
                        if ttft is None:
                            ttft = time.perf_counter() - started
                        pieces.append(content)
                        if on_token is not None:
                            on_token(content)
                    if data.get("done"):
                        stats = data
        except httpx.ConnectError as exc:
            raise OllamaNotRunningError(
                f"Cannot reach Ollama at {self.settings.ollama_host}"
            ) from exc
        except httpx.TimeoutException as exc:
            raise OllamaTimeoutError(
                f"generation exceeded {self.settings.request_timeout:.0f}s"
            ) from exc
        except httpx.HTTPError as exc:
            raise OllamaError(f"Connection problem while generating: {exc}") from exc

        return GenerationResult(
            text="".join(pieces),
            model=str(stats.get("model", model)),
            prompt_tokens=int(stats.get("prompt_eval_count", 0) or 0),
            completion_tokens=int(stats.get("eval_count", 0) or 0),
            total_duration_ns=int(stats.get("total_duration", 0) or 0),
            load_duration_ns=int(stats.get("load_duration", 0) or 0),
            eval_duration_ns=int(stats.get("eval_duration", 0) or 0),
            ttft_seconds=ttft,
            wall_seconds=time.perf_counter() - started,
            extra={
                "options": dict(requested_options),
                # "stop" | "length" | ... — lets callers detect a cut-off reply.
                "done_reason": str(stats.get("done_reason", "")),
            },
        )

    def chat_json(
        self,
        messages: Sequence[ChatMessage],
        *,
        model: str | None = None,
        options: dict[str, Any] | None = None,
        on_token: Callable[[str], None] | None = None,
        retries: int = 1,
    ) -> tuple[Any, GenerationResult]:
        """Chat with ``format=json`` and one repair attempt if the JSON is bad."""
        result = self.chat(messages, model=model, options=options, on_token=on_token, fmt="json")
        try:
            return extract_json(result.text), result
        except StructuredOutputError:
            if retries <= 0:
                raise
            logger.info("model returned invalid JSON; asking for a repair")
            repair = [
                *messages,
                ChatMessage("assistant", result.text[:2000]),
                ChatMessage("user", "Return ONLY a valid JSON object and nothing else."),
            ]
            repaired = self.chat(
                repair, model=model, options=options, on_token=on_token, fmt="json"
            )
            return extract_json(repaired.text), repaired

    # --- embeddings -------------------------------------------------------
    def embed(self, texts: Sequence[str], *, model: str | None = None) -> list[list[float]]:
        model = model or self.settings.embedding_model
        try:
            response = self._client.post(
                "/api/embed",
                json={"model": model, "input": list(texts)},
                timeout=max(60.0, self.settings.request_timeout / 2),
            )
            response.raise_for_status()
            vectors = response.json().get("embeddings") or []
        except httpx.HTTPError as exc:
            raise OllamaError(f"embedding failed for {model}: {exc}") from exc
        return [[float(v) for v in vector] for vector in vectors]


def _is_transient(error: OllamaError) -> bool:
    """A 5xx from Ollama is worth another try; a 4xx is not."""
    message = str(error)
    if "HTTP " not in message:
        return True  # connection-level failure
    try:
        status = int(message.split("HTTP ", 1)[1][:3])
    except (IndexError, ValueError):
        return False
    return status in RETRY_STATUS


def normalize_model_name(name: str) -> str:
    """Canonical tag for presence checks."""
    cleaned = name.strip().lower()
    return cleaned if ":" in cleaned else f"{cleaned}:latest"
