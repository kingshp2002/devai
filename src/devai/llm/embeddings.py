"""Embeddings that are independent from the chat model.

Two providers, same interface:

* :class:`OllamaEmbeddingProvider` — real semantic embeddings (e.g.
  ``nomic-embed-text``) when the model is already installed locally.
* :class:`HashingEmbeddingProvider` — a deterministic, dependency-free
  fallback (hashed identifier/trigram features).  It is lexical rather than
  semantic, but it keeps RAG fully offline with zero extra RAM and is enough to
  retrieve the right function by name or path.

Nothing is downloaded implicitly: if the embedding model is absent we fall back
instead of pulling hundreds of megabytes.
"""

from __future__ import annotations

import hashlib
import math
import re
from array import array
from collections import Counter
from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from devai.config import Settings, get_settings
from devai.llm.base import LLMError
from devai.llm.ollama_client import OllamaClient

_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|\d+")
_CAMEL_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+")
_STOPWORDS = frozenset(
    """a an and are as at be by for from has have if in into is it its of on or that the
    to was were will with this these those we you they not no can may""".split()
)


class EmbeddingError(LLMError):
    """The embedding backend failed."""


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Minimal contract: batch-embed texts into equal-length vectors."""

    name: str
    dim: int

    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


def tokenize_identifiers(text: str) -> list[str]:
    """Split code into informative lowercase tokens (identifiers + subtokens)."""
    tokens: list[str] = []
    for match in _TOKEN_RE.findall(text):
        lowered = match.lower()
        if lowered in _STOPWORDS or len(lowered) < 2:
            continue
        tokens.append(lowered)
        for part in _CAMEL_RE.findall(match):
            part = part.lower()
            if len(part) > 2 and part not in _STOPWORDS and part != lowered:
                tokens.append(part)
        if "_" in match:
            for part in match.split("_"):
                part = part.lower()
                if len(part) > 2 and part not in _STOPWORDS:
                    tokens.append(part)
    return tokens


def _hash_token(token: str, dim: int) -> tuple[int, float]:
    digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
    value = int.from_bytes(digest, "little")
    index = value % dim
    sign = 1.0 if (value >> 63) & 1 else -1.0
    return index, sign


class HashingEmbeddingProvider:
    """Deterministic hashed bag-of-features embedding (no model, no download)."""

    def __init__(self, dim: int = 512) -> None:
        self.dim = dim
        self.name = f"hashing-b{dim}"

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._embed_one(text) for text in texts]

    def _embed_one(self, text: str) -> list[float]:
        vector = [0.0] * self.dim
        tokens = tokenize_identifiers(text)
        if not tokens:
            return vector
        counts = Counter(tokens)
        for token, count in counts.items():
            index, sign = _hash_token(token, self.dim)
            vector[index] += sign * (1.0 + math.log(count))
            # Character trigrams help with typos and partial identifiers.
            padded = f"<{token}>"
            for i in range(max(0, len(padded) - 2)):
                gram = padded[i : i + 3]
                g_index, g_sign = _hash_token(f"#{gram}", self.dim)
                vector[g_index] += g_sign * 0.25
        norm = math.sqrt(sum(v * v for v in vector))
        if norm:
            vector = [v / norm for v in vector]
        return vector


class OllamaEmbeddingProvider:
    """Semantic embeddings from a locally installed Ollama embedding model."""

    def __init__(self, client: OllamaClient, model: str) -> None:
        self.client = client
        self.model = model
        self.name = f"ollama:{model}"
        self.dim = 0  # learned from the first response

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        items = list(texts)
        if not items:
            return []
        try:
            response = self.client._client.post(  # noqa: SLF001 - same package boundary
                "/api/embed", json={"model": self.model, "input": items}, timeout=120.0
            )
            response.raise_for_status()
            vectors = response.json().get("embeddings")
        except Exception as exc:  # httpx + JSON problems share one remediation
            raise EmbeddingError(f"embedding model {self.model} failed: {exc}") from exc
        if not isinstance(vectors, list) or len(vectors) != len(items):
            raise EmbeddingError(f"embedding model {self.model} returned an unexpected payload")
        result = [[float(v) for v in vector] for vector in vectors]
        self.dim = len(result[0]) if result else self.dim
        return result


def resolve_embedder(
    settings: Settings | None = None,
    *,
    client: OllamaClient | None = None,
    allow_ollama: bool = True,
) -> EmbeddingProvider:
    """Use the Ollama embedding model when it is already installed, else hash."""
    settings = settings or get_settings()
    if allow_ollama and settings.embedding_model:
        own_client = client is None
        client = client or OllamaClient(settings)
        try:
            if client.has_model(settings.embedding_model):
                return OllamaEmbeddingProvider(client, settings.embedding_model)
        except LLMError:
            pass
        finally:
            if own_client:
                client.close()
    return HashingEmbeddingProvider(dim=settings.embedding_dim)


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if not na or not nb:
        return 0.0
    return dot / (na * nb)


def pack_embedding(vector: Sequence[float]) -> bytes:
    """Compact BLOB form (float32) for SQLite."""
    return array("f", vector).tobytes()


def unpack_embedding(blob: bytes | memoryview | None) -> list[float]:
    if not blob:
        return []
    values = array("f")
    values.frombytes(bytes(blob))
    return list(values)
