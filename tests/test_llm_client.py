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
