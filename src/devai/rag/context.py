"""Dependency-aware context selection.

The model has a small window, so retrieval must be selective rather than
exhaustive.  This module turns raw hits into a prompt block by:

* ranking semantic/lexical hits and boosting files named in the request,
* expanding each top file with its local dependencies/dependents from the
  import graph (so a change to a view brings its serializer and model),
* extracting the class/function a request talks about instead of a whole file,
* removing duplicate and overlapping chunks,
* capping chunks per file and fitting everything into a token budget.

It never reads the whole project into the prompt; the returned bundle records
what was dropped so the agent can report it honestly.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from pathlib import Path

from devai.quality.checks import Definition, extract_definition_source, python_definitions
from devai.rag.retriever import Retriever
from devai.rag.store import Hit
from devai.utils.tokens import estimate_tokens, truncate_to_tokens

_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")
_FILE_MENTION = re.compile(r"[\w./-]+\.(?:py|js|ts|tsx|jsx|html|toml|json|md|ya?ml)")


@dataclass(slots=True)
class ContextItem:
    path: str
    start_line: int
    end_line: int
    symbol: str
    kind: str
    text: str
    score: float = 0.0
    reason: str = "retrieval"

    @property
    def citation(self) -> str:
        return f"{self.path}:{self.start_line}-{self.end_line}"

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "symbol": self.symbol,
            "kind": self.kind,
            "score": round(self.score, 4),
            "reason": self.reason,
        }


@dataclass(slots=True)
class ContextBundle:
    query: str
    items: list[ContextItem] = field(default_factory=list)
    dropped: int = 0
    tokens: int = 0
    budget: int = 0

    @property
    def files(self) -> list[str]:
        seen: list[str] = []
        for item in self.items:
            if item.path not in seen:
                seen.append(item.path)
        return seen

    @property
    def citations(self) -> list[str]:
        return [item.citation for item in self.items]

    def text(self) -> str:
        if not self.items:
            return ""
        return "\n\n".join(_format_item(item) for item in self.items)

    def to_dict(self) -> dict[str, object]:
        return {
            "query": self.query,
            "budget": self.budget,
            "tokens": self.tokens,
            "dropped": self.dropped,
            "files": self.files,
            "items": [item.to_dict() for item in self.items],
        }


def _format_item(item: ContextItem) -> str:
    """One prompt block, headed by the exact citation it came from."""
    symbol = f", {item.symbol}" if item.symbol else ""
    return f"--- {item.citation} ({item.kind}{symbol}; {item.reason}) ---\n{item.text}"


def _overlaps(a: ContextItem, b: ContextItem) -> bool:
    if a.path != b.path:
        return False
    return not (a.end_line < b.start_line or b.end_line < a.start_line)


def _normalized(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def dedupe_items(items: list[ContextItem]) -> tuple[list[ContextItem], int]:
    """Drop identical text and merge/lower-rank overlapping ranges per file."""
    kept: list[ContextItem] = []
    dropped = 0
    seen_text: set[str] = set()
    for item in items:
        key = _normalized(item.text)
        if key and key in seen_text:
            dropped += 1
            continue
        if key:
            seen_text.add(key)
        shadowed = next((existing for existing in kept if _overlaps(existing, item)), None)
        if shadowed is not None:
            dropped += 1
            if item.score > shadowed.score:
                kept.remove(shadowed)
                kept.append(item)
            continue
        kept.append(item)
    return kept, dropped


class ContextBuilder:
    """Build a small, dependency-aware prompt block for one request."""

    def __init__(
        self,
        retriever: Retriever | None,
        root: Path | str,
        *,
        budget_tokens: int = 1400,
        max_per_file: int = 2,
        graph: object | None = None,
    ) -> None:
        self.retriever = retriever
        self.root = Path(root).resolve()
        self.budget_tokens = budget_tokens
        self.max_per_file = max_per_file
        self._graph = graph

    # --- public -----------------------------------------------------------
    def build(self, query: str, *, extra_files: list[str] | None = None) -> ContextBundle:
        bundle = ContextBundle(query=query, budget=self.budget_tokens)
        query = query.strip()
        if not query:
            return bundle

        candidates: list[ContextItem] = []
        if self.retriever is not None:
            try:
                result = self.retriever.search(query, limit=max(8, self.budget_tokens // 120))
            except Exception:
                result = None
            if result is not None:
                candidates.extend(self._from_hits(result.hits))
                mentioned = self._mentioned_files(query)
                if mentioned:
                    candidates.extend(self._symbol_hits(mentioned, query))

        candidates.extend(self._path_matches(query))
        candidates.extend(self._extra_file_items(extra_files or []))
        candidates.extend(self._dependency_items(candidates, query))

        ranked = self._rank(candidates, query)
        deduped, dropped = dedupe_items(ranked)

        per_file: dict[str, int] = {}
        selected: list[ContextItem] = []
        used = 0
        for item in deduped:
            count = per_file.get(item.path, 0)
            if count >= self.max_per_file:
                dropped += 1
                continue
            remaining = self.budget_tokens - used
            if remaining < 60:
                dropped += 1
                continue
            # The citation header is part of the prompt, so it counts too.
            header_cost = estimate_tokens(_format_item(replace(item, text="")))
            budget_for_text = remaining - header_cost
            if budget_for_text < 20:
                dropped += 1
                continue
            text = item.text
            if estimate_tokens(text) > budget_for_text:
                text = truncate_to_tokens(text, budget_for_text)
            if not text.strip():
                dropped += 1
                continue
            candidate = replace(item, text=text)
            cost = estimate_tokens(_format_item(candidate))
            if cost > remaining:
                dropped += 1
                continue
            selected.append(candidate)
            per_file[item.path] = count + 1
            used += cost

        bundle.items = selected
        bundle.dropped = dropped
        bundle.tokens = used
        return bundle

    # --- sources ----------------------------------------------------------
    def _from_hits(self, hits: list[Hit]) -> list[ContextItem]:
        items = []
        for hit in hits:
            if not self._inside_root(hit.path):
                continue
            items.append(
                ContextItem(
                    path=hit.path,
                    start_line=hit.start_line,
                    end_line=hit.end_line,
                    symbol=hit.symbol,
                    kind=hit.kind,
                    text=hit.content,
                    score=float(hit.score),
                )
            )
        return items

    def _mentioned_files(self, query: str) -> list[str]:
        found: list[str] = []
        for raw in _FILE_MENTION.findall(query):
            normalized = raw.lstrip("./")
            if (self.root / normalized).is_file() and normalized not in found:
                found.append(normalized)
        return found

    def _path_matches(self, query: str) -> list[ContextItem]:
        items: list[ContextItem] = []
        for rel in self._mentioned_files(query):
            path = self.root / rel
            try:
                text = path.read_text(encoding="utf-8", errors="replace")[:12000]
            except OSError:
                continue
            items.append(
                ContextItem(
                    path=rel,
                    start_line=1,
                    end_line=max(1, text.count("\n") + 1),
                    symbol="",
                    kind="file",
                    text=text,
                    score=0.75,
                    reason="named in request",
                )
            )
        return items

    def _symbol_hits(self, files: list[str], query: str) -> list[ContextItem]:
        """Extract the exact class/function the request names, not the whole file."""
        identifiers = set(_IDENTIFIER.findall(query))
        items: list[ContextItem] = []
        for rel in files:
            try:
                text = (self.root / rel).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for definition in python_definitions(text):
                short = definition.name.split(".")[-1]
                if short in identifiers or definition.name in identifiers:
                    items.append(
                        ContextItem(
                            path=rel,
                            start_line=definition.start_line,
                            end_line=definition.end_line,
                            symbol=definition.name,
                            kind=definition.kind,
                            text=extract_definition_source(text, definition),
                            score=1.0,
                            reason="named symbol",
                        )
                    )
        return items

    def _extra_file_items(self, files: list[str]) -> list[ContextItem]:
        items: list[ContextItem] = []
        for rel in files:
            rel = rel.lstrip("./")
            path = self.root / rel
            if not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")[:8000]
            except OSError:
                continue
            items.append(
                ContextItem(
                    path=rel,
                    start_line=1,
                    end_line=max(1, text.count("\n") + 1),
                    symbol="",
                    kind="file",
                    text=text,
                    score=0.6,
                    reason="requested",
                )
            )
        return items

    def _graph_data(self):
        if self._graph is not None:
            return self._graph
        try:
            from devai.project.imports import build_import_graph

            self._graph = build_import_graph(self.root)
        except Exception:
            self._graph = None
        return self._graph

    def _dependency_items(self, candidates: list[ContextItem], query: str) -> list[ContextItem]:
        graph = self._graph_data()
        if graph is None:
            return []
        top_files = []
        for item in sorted(candidates, key=lambda candidate: -candidate.score)[:3]:
            if item.path not in top_files:
                top_files.append(item.path)
        items: list[ContextItem] = []
        for rel in top_files:
            neighbours = [*graph.dependencies(rel)[:2], *graph.dependents(rel)[:2]]
            for neighbour in neighbours:
                if neighbour in top_files:
                    continue
                path = self.root / neighbour
                try:
                    text = path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                definitions = self._compact_definitions(text)
                if not definitions:
                    continue
                items.append(
                    ContextItem(
                        path=neighbour,
                        start_line=1,
                        end_line=max(1, text.count("\n") + 1),
                        symbol="",
                        kind="signatures",
                        text=definitions,
                        score=0.45,
                        reason=f"import graph neighbour of {rel}",
                    )
                )
        return items

    def _compact_definitions(self, text: str) -> str:
        """Signatures plus docstrings: cheap orientation for a neighbour file."""
        definitions: list[Definition] = python_definitions(text)
        if not definitions:
            return truncate_to_tokens(text, 150)
        lines = [definition.signature for definition in definitions[:14]]
        return "\n".join(lines)

    def _rank(self, items: list[ContextItem], query: str) -> list[ContextItem]:
        """Boost hits whose path or symbol terms appear in the request."""
        tokens = {token.lower() for token in _IDENTIFIER.findall(query)}
        ranked: list[ContextItem] = []
        for item in items:
            boost = 0.0
            path_tokens = {part.lower() for part in re.split(r"[^A-Za-z0-9_]+", item.path)}
            boost += 0.08 * len(tokens & path_tokens)
            if item.symbol and item.symbol.lower() in query.lower():
                boost += 0.25
            if item.path.startswith("tests/"):
                boost -= 0.05
            ranked.append(
                ContextItem(
                    path=item.path,
                    start_line=item.start_line,
                    end_line=item.end_line,
                    symbol=item.symbol,
                    kind=item.kind,
                    text=item.text,
                    score=item.score + boost,
                    reason=item.reason,
                )
            )
        return sorted(ranked, key=lambda candidate: (-candidate.score, candidate.start_line))

    def _inside_root(self, rel: str) -> bool:
        try:
            (self.root / rel).resolve().relative_to(self.root)
        except (ValueError, OSError):
            return False
        return True
