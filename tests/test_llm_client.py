from __future__ import annotations

import pytest

from devai.llm.base import ChatMessage, GenerationResult
from devai.llm.ollama_client import (
    OllamaError,
    OllamaNotRunningError,
    normalize_model_name,
    parse_stream_line,
)


def test_chat_message_serialises():
    assert ChatMessage("user", "hi").as_dict() == {"role": "user", "content": "hi"}


def test_parse_stream_line_reads_json_text_and_bytes():
    payload = '{"message": {"content": "hello"}, "done": false}'
    assert parse_stream_line(payload)["message"]["content"] == "hello"
    assert parse_stream_line(payload.encode())["done"] is False


def test_parse_stream_line_skips_blank_lines():
    assert parse_stream_line("   ") is None
    assert parse_stream_line(b"") is None


def test_parse_stream_line_rejects_garbage():
    with pytest.raises(OllamaError):
        parse_stream_line("{not json")
    with pytest.raises(OllamaError):
        parse_stream_line("[1, 2, 3]")


def test_tokens_per_second_uses_eval_duration():
    result = GenerationResult(
        text="x",
        model="m",
        completion_tokens=100,
        eval_duration_ns=2_000_000_000,
    )
    assert result.tokens_per_second == pytest.approx(50.0)


def test_tokens_per_second_is_safe_without_timing():
    assert GenerationResult(text="", model="m").tokens_per_second == 0.0


def test_load_seconds_conversion():
    assert GenerationResult(text="", model="m", load_duration_ns=1_500_000_000).load_seconds == 1.5


def test_normalize_model_name_adds_latest():
    assert normalize_model_name("qwen2.5-coder") == "qwen2.5-coder:latest"
    assert normalize_model_name(" Qwen2.5-Coder:0.5b ") == "qwen2.5-coder:0.5b"


def test_error_hierarchy():
    assert issubclass(OllamaNotRunningError, OllamaError)


def test_chat_sends_the_json_schema_as_format():
    import json

    import httpx

    from devai.config import Settings
    from devai.llm.ollama_client import OllamaClient

    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        # The client asks for the server version before trusting a JSON Schema.
        if request.url.path == "/api/version":
            return httpx.Response(200, json={"version": "0.5.4"})
        seen.update(json.loads(request.content))
        body = json.dumps({"message": {"content": "{}"}, "done": True}) + "\n"
        return httpx.Response(200, content=body.encode("utf-8"))

    http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://test")
    client = OllamaClient(Settings(), client=http)
    schema = {"type": "object", "properties": {"summary": {"type": "string"}}}

    result = client.chat([ChatMessage("user", "hi")], fmt=schema)

    assert seen["format"] == schema
    assert result.text == "{}"
    http.close()


def test_old_ollama_falls_back_to_plain_json_format():
    """A server without JSON Schema support must not silently get the schema."""
    import json

    import httpx

    from devai.config import Settings
    from devai.llm.ollama_client import OllamaClient

    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/version":
            return httpx.Response(200, json={"version": "0.4.7"})
        seen.update(json.loads(request.content))
        body = json.dumps({"message": {"content": "{}"}, "done": True}) + "\n"
        return httpx.Response(200, content=body.encode("utf-8"))

    http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://test")
    client = OllamaClient(Settings(), client=http)

    client.chat([ChatMessage("user", "hi")], fmt={"type": "object"})

    assert seen["format"] == "json"
    http.close()


def _client(handler, **overrides):
    import httpx

    from devai.config import Settings
    from devai.llm.ollama_client import OllamaClient

    settings = Settings(**overrides)
    http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://test")
    return OllamaClient(settings, client=http), http


def test_a_stream_that_breaks_after_output_is_not_retried():
    """Repeated tokens already shown to the user must not appear twice."""
    import json

    calls = {"n": 0}

    def handler(request):
        import httpx

        calls["n"] += 1
        first = json.dumps({"message": {"content": "partial"}, "done": False})
        body = first + "\n{not json\n"
        return httpx.Response(200, content=body.encode("utf-8"))

    client, http = _client(handler, max_retries=2, retry_backoff=0.01)
    seen: list[str] = []
    try:
        with pytest.raises(OllamaError) as excinfo:
            client.chat([ChatMessage("user", "hi")], on_token=seen.append)
    finally:
        http.close()

    assert calls["n"] == 1
    assert "not retried" in str(excinfo.value)
    assert seen == ["partial"]


def test_a_read_timeout_is_reported_and_not_retried():
    import httpx

    from devai.llm.ollama_client import OllamaTimeoutError

    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        raise httpx.ReadTimeout("idle stream", request=request)

    client, http = _client(handler, max_retries=2, retry_backoff=0.01)
    try:
        with pytest.raises(OllamaTimeoutError):
            client.chat([ChatMessage("user", "hi")])
    finally:
        http.close()
    assert calls["n"] == 1


def test_a_transient_503_before_any_token_is_retried_once():
    import json

    import httpx

    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(503, json={"error": "loading model"})
        body = json.dumps({"message": {"content": "ok"}, "done": True}) + "\n"
        return httpx.Response(200, content=body.encode("utf-8"))

    client, http = _client(handler, max_retries=1, retry_backoff=0.01)
    try:
        result = client.chat([ChatMessage("user", "hi")])
    finally:
        http.close()

    assert result.text == "ok"
    assert calls["n"] == 2
    assert result.attempts == 2
