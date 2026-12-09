"""LLM layer: provider-agnostic interfaces plus the Ollama implementation."""

from devai.llm.base import (
    ChatMessage,
    GenerationResult,
    LLMError,
    LLMProvider,
    StructuredOutputError,
    extract_json,
)
from devai.llm.catalog import ModelSpec, get_spec, recommend
from devai.llm.embeddings import (
    EmbeddingProvider,
    HashingEmbeddingProvider,
    OllamaEmbeddingProvider,
    resolve_embedder,
)
from devai.llm.ollama_client import (
    OllamaClient,
    OllamaError,
    OllamaNotRunningError,
    OllamaTimeoutError,
)

__all__ = [
    "ChatMessage",
    "EmbeddingProvider",
    "GenerationResult",
    "HashingEmbeddingProvider",
    "LLMError",
    "LLMProvider",
    "ModelSpec",
    "OllamaClient",
    "OllamaEmbeddingProvider",
    "OllamaError",
    "OllamaNotRunningError",
    "OllamaTimeoutError",
    "StructuredOutputError",
    "extract_json",
    "get_spec",
    "recommend",
    "resolve_embedder",
]
