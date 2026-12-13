"""SQLite-backed vector store (brute force, exact).

For a project this size (thousands of chunks, 512–768 dimensions) an exact
cosine scan takes milliseconds and needs no extra process, no memory-mapped
index and no build step.  The class is deliberately narrow so a FAISS or
sqlite-vec backend can replace it without touching callers.

Every document carries its indexing ``root`` so one database can safely hold
several projects without their relative paths colliding.
"""

from __future__ import annotations

import heapq
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from devai.db.connection import open_db
from devai.llm.embeddings import cosine_similarity, pack_embedding, unpack_embedding


@dataclass(slots=True)
class Hit:
    """One retrieved chunk with its source location."""

    path: str
    start_line: int
    end_line: int
    symbol: str
    kind: str
    content: str
    score: float = 0.0
    language: str = "text"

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
        }


@dataclass(slots=True)
class DocumentRow:
    id: int
    path: str
    language: str
    size_bytes: int
    mtime: float
    sha256: str


@dataclass(slots=True)
class StoreStats:
    documents: int = 0
    chunks: int = 0
    embedded: int = 0
    dim: int = 0
    providers: list[str] = field(default_factory=list)
    bytes: int = 0

    def to_dict(self) -> dict[str, object]:
        return {
            "documents": self.documents,
            "chunks": self.chunks,
            "embedded": self.embedded,
            "dim": self.dim,
            "providers": self.providers,
            "bytes": self.bytes,
        }


class VectorStore:
    """Documents + chunks + embeddings in one SQLite file, scoped by root."""

    def __init__(self, db_path: Path | str | None = None, *, scope: str = "") -> None:
        self.db_path = Path(db_path) if db_path is not None else None
        self.scope = scope
        self._conn: sqlite3.Connection = open_db(self.db_path)

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> VectorStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # --- documents --------------------------------------------------------
    def get_document(self, path: str) -> DocumentRow | None:
        row = self._conn.execute(
            "SELECT id, path, language, size_bytes, mtime, sha256 FROM documents"
            " WHERE path = ? AND root = ?",
            (path, self.scope),
        ).fetchone()
        if row is None:
            return None
        return DocumentRow(
            id=int(row["id"]),
            path=str(row["path"]),
            language=str(row["language"]),
            size_bytes=int(row["size_bytes"]),
            mtime=float(row["mtime"]),
            sha256=str(row["sha256"]),
        )

    def upsert_document(
        self,
        path: str,
        *,
        language: str,
        size_bytes: int,
        mtime: float,
        sha256: str,
    ) -> int:
        self._conn.execute(
            "INSERT INTO documents(path, root, language, size_bytes, mtime, sha256)"
            " VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(root, path) DO UPDATE SET root=excluded.root,"
            " language=excluded.language, size_bytes=excluded.size_bytes,"
            " mtime=excluded.mtime, sha256=excluded.sha256,"
            " indexed_at=strftime('%Y-%m-%dT%H:%M:%SZ','now')",
            (path, self.scope, language, size_bytes, mtime, sha256),
        )
        self._conn.commit()
        row = self._conn.execute(
            "SELECT id FROM documents WHERE path = ? AND root = ?", (path, self.scope)
        ).fetchone()
        return int(row["id"])

    def delete_document(self, path: str) -> bool:
        cursor = self._conn.execute(
            "DELETE FROM documents WHERE path = ? AND root = ?", (path, self.scope)
        )
        self._conn.commit()
        return bool(cursor.rowcount)

    def document_paths(self) -> set[str]:
        return {
            str(row["path"])
            for row in self._conn.execute(
                "SELECT path FROM documents WHERE root = ?", (self.scope,)
            ).fetchall()
        }

    def list_documents(self, limit: int = 50) -> list[dict[str, object]]:
        rows = self._conn.execute(
            "SELECT d.path, d.language, d.size_bytes, COUNT(c.id) AS chunks"
            " FROM documents d LEFT JOIN chunks c ON c.document_id = d.id"
            " WHERE d.root = ? GROUP BY d.id ORDER BY d.path LIMIT ?",
            (self.scope, limit),
        ).fetchall()
        return [dict(row) for row in rows]

    # --- chunks -----------------------------------------------------------
    def replace_chunks(
        self,
        document_id: int,
        items: Sequence[tuple[object, Sequence[float]]],
        *,
        provider: str,
    ) -> int:
        """Replace every chunk of a document atomically."""
        self._conn.execute("DELETE FROM chunks WHERE document_id = ?", (document_id,))
        for chunk, vector in items:
            self._conn.execute(
                "INSERT INTO chunks(document_id, ordinal, kind, symbol, start_line, end_line,"
                " content, tokens, embedding, embedding_provider, dim)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    document_id,
                    int(chunk.ordinal),
                    str(getattr(chunk, "kind", "code")),
                    str(getattr(chunk, "symbol", "")),
                    int(getattr(chunk, "start_line", 0)),
                    int(getattr(chunk, "end_line", 0)),
                    str(getattr(chunk, "content", "")),
                    int(getattr(chunk, "tokens", 0)),
                    pack_embedding(vector) if vector else None,
                    provider,
                    len(vector),
                ),
            )
        self._conn.commit()
        return len(items)

    def chunk_count(self, document_id: int) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS n FROM chunks WHERE document_id = ?", (document_id,)
        ).fetchone()
        return int(row["n"]) if row else 0

    # --- search -----------------------------------------------------------
    def search(
        self,
        embedding: Sequence[float],
        *,
        limit: int = 6,
        path_prefix: str = "",
    ) -> list[Hit]:
        """Exact cosine top-k over chunks with a matching dimension."""
        if not embedding:
            return []
        dim = len(embedding)
        sql = (
            "SELECT c.content, c.start_line, c.end_line, c.symbol, c.kind, c.embedding,"
            " d.path, d.language"
            " FROM chunks c JOIN documents d ON d.id = c.document_id"
            " WHERE d.root = ? AND c.dim = ? AND c.embedding IS NOT NULL"
        )
        params: list[object] = [self.scope, dim]
        if path_prefix:
            sql += " AND d.path LIKE ?"
            params.append(f"{path_prefix}%")
        rows = self._conn.execute(sql, params).fetchall()

        best: list[tuple[float, Hit]] = []
        for row in rows:
            vector = unpack_embedding(row["embedding"])
            if not vector:
                continue
            score = cosine_similarity(embedding, vector)
            hit = Hit(
                path=str(row["path"]),
                start_line=int(row["start_line"]),
                end_line=int(row["end_line"]),
                symbol=str(row["symbol"]),
                kind=str(row["kind"]),
                content=str(row["content"]),
                score=score,
                language=str(row["language"]),
            )
            best.append((score, hit))
        top = heapq.nlargest(limit, best, key=lambda item: item[0])
        return [hit for _, hit in top]

    def lexical_search(self, query: str, *, limit: int = 6) -> list[Hit]:
        """Fallback when no embedding is available: token LIKE matching."""
        tokens = [t for t in query.split() if len(t) > 2][:6]
        if not tokens:
            return []
        clause = " OR ".join("c.content LIKE ?" for _ in tokens)
        rows = self._conn.execute(
            "SELECT c.content, c.start_line, c.end_line, c.symbol, c.kind, d.path, d.language"
            f" FROM chunks c JOIN documents d ON d.id = c.document_id"
            f" WHERE d.root = ? AND ({clause}) LIMIT ?",
            [self.scope, *[f"%{t}%" for t in tokens], limit],
        ).fetchall()
        return [
            Hit(
                path=str(row["path"]),
                start_line=int(row["start_line"]),
                end_line=int(row["end_line"]),
                symbol=str(row["symbol"]),
                kind=str(row["kind"]),
                content=str(row["content"]),
                score=0.0,
                language=str(row["language"]),
            )
            for row in rows
        ]

    # --- maintenance ------------------------------------------------------
    def stats(self) -> StoreStats:
        docs = int(
            self._conn.execute(
                "SELECT COUNT(*) FROM documents WHERE root = ?", (self.scope,)
            ).fetchone()[0]
        )
        chunks = int(
            self._conn.execute(
                "SELECT COUNT(*) FROM chunks c JOIN documents d ON d.id = c.document_id"
                " WHERE d.root = ?",
                (self.scope,),
            ).fetchone()[0]
        )
        embedded = int(
            self._conn.execute(
                "SELECT COUNT(*) FROM chunks c JOIN documents d ON d.id = c.document_id"
                " WHERE d.root = ? AND c.embedding IS NOT NULL",
                (self.scope,),
            ).fetchone()[0]
        )
        providers = [
            str(row[0])
            for row in self._conn.execute(
                "SELECT DISTINCT c.embedding_provider FROM chunks c"
                " JOIN documents d ON d.id = c.document_id"
                " WHERE d.root = ? AND c.embedding_provider != ''",
                (self.scope,),
            ).fetchall()
        ]
        dim_row = self._conn.execute(
            "SELECT MAX(c.dim) FROM chunks c JOIN documents d ON d.id = c.document_id"
            " WHERE d.root = ?",
            (self.scope,),
        ).fetchone()
        try:
            size = self.db_path.stat().st_size if self.db_path and self.db_path.exists() else 0
        except OSError:
            size = 0
        return StoreStats(
            documents=docs,
            chunks=chunks,
            embedded=embedded,
            dim=int(dim_row[0] or 0) if dim_row else 0,
            providers=providers,
            bytes=size,
        )

    def clear(self) -> None:
        self._conn.execute(
            "DELETE FROM chunks WHERE document_id IN (SELECT id FROM documents WHERE root = ?)",
            (self.scope,),
        )
        self._conn.execute("DELETE FROM documents WHERE root = ?", (self.scope,))
        self._conn.commit()

    def record_error(self, path: str, error: str) -> None:
        self._conn.execute(
            "INSERT INTO index_errors(path, error) VALUES (?, ?)", (path, error[:1000])
        )
        self._conn.commit()

    def recent_errors(self, limit: int = 10) -> list[dict[str, object]]:
        rows = self._conn.execute(
            "SELECT path, error, created_at FROM index_errors ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(row) for row in rows]
