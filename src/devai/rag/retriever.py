"""Retrieval with citations.

Everything the agent puts into a prompt from the codebase comes through here,
so every claim it makes can be traced back to ``path:line-line``.
"""

from __future__ import annotations

from dataclasses import dataclass

from devai.config import Settings, get_settings
from devai.llm.embeddings import EmbeddingProvider
from devai.rag.store import Hit, VectorStore
from devai.utils.tokens import estimate_tokens, truncate_to_tokens


@dataclass(slots=True)
class RetrievalResult:
    query: str
    hits: list[Hit]
    provider: str = ""
    used_lexical_fallback: bool = False

    def citations(self) -> list[str]:
        return [hit.citation for hit in self.hits]

    def to_dict(self) -> dict[str, object]:
        return {
            "query": self.query,
            "provider": self.provider,
            "lexical_fallback": self.used_lexical_fallback,
            "hits": [hit.to_dict() for hit in self.hits],
        }


class Retriever:
    """Embed the query once, scan the store, return ranked, cited chunks."""

    def __init__(
        self,
        store: VectorStore,
        embedder: EmbeddingProvider,
        *,
        settings: Settings | None = None,
    ) -> None:
        self.store = store
        self.embedder = embedder
        self.settings = settings or get_settings()

    def search(
        self, query: str, *, limit: int | None = None, path_prefix: str = ""
    ) -> RetrievalResult:
        limit = limit or self.settings.rag_top_k
        query = query.strip()
        if not query:
            return RetrievalResult(query, [], self.embedder.name)

        fallback = False
        try:
            vectors = self.embedder.embed([query])
        except Exception:
            vectors = []
        hits: list[Hit] = []
        if vectors and vectors[0]:
            hits = self.store.search(vectors[0], limit=limit, path_prefix=path_prefix)
        if not hits:
            hits = self.store.lexical_search(query, limit=limit)
            fallback = True
        return RetrievalResult(
            query=query,
            hits=hits,
            provider=self.embedder.name,
            used_lexical_fallback=fallback,
        )

    def context_block(
        self,
        query: str,
        *,
        limit: int | None = None,
        max_tokens: int = 2500,
    ) -> tuple[str, RetrievalResult]:
        """Prompt-ready context where each block starts with its citation."""
        limit = limit or self.settings.rag_top_k
        result = self.search(query, limit=limit)
        if not result.hits:
            return "", result
        parts: list[str] = []
        used = 0
        for hit in result.hits:
            header = f"--- {hit.citation} ({hit.kind}{', ' + hit.symbol if hit.symbol else ''}) ---"
            body = truncate_to_tokens(hit.content, max(80, max_tokens // max(1, limit)))
            block = f"{header}\n{body}"
            cost = estimate_tokens(block)
            if used + cost > max_tokens:
                break
            parts.append(block)
            used += cost
        return "\n\n".join(parts), result
