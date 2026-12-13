"""Incremental project indexing.

Re-indexing the whole tree on every question would burn CPU on a 4-core
laptop.  Instead each file is keyed by its content hash: unchanged files are
skipped, changed files are re-chunked, deleted files are dropped.
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from devai.config import Settings, get_settings
from devai.llm.embeddings import EmbeddingProvider
from devai.project.ignore import IgnoreRules
from devai.project.scanner import detect_language, iter_project_files, read_text_file
from devai.rag.chunker import chunk_file
from devai.rag.store import VectorStore


@dataclass(slots=True)
class IndexReport:
    root: str
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    removed: int = 0
    skipped: int = 0
    chunks: int = 0
    errors: list[str] = None  # type: ignore[assignment]
    seconds: float = 0.0
    provider: str = ""
    dim: int = 0

    def __post_init__(self) -> None:
        if self.errors is None:
            self.errors = []

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

    def summary(self) -> str:
        return (
            f"{self.added} added, {self.updated} updated, {self.unchanged} unchanged, "
            f"{self.removed} removed, {self.chunks} chunks in {self.seconds:.1f}s "
            f"({self.provider})"
        )


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def index_project(
    root: Path | str,
    *,
    store: VectorStore,
    embedder: EmbeddingProvider,
    settings: Settings | None = None,
    max_files: int | None = None,
    force: bool = False,
) -> IndexReport:
    """Bring the index in sync with the working tree."""
    settings = settings or get_settings()
    root = Path(root).resolve()
    # The indexed root *is* the store scope: paths are stored relative to it.
    store.scope = str(root)
    started = time.perf_counter()
    report = IndexReport(root=str(root), provider=embedder.name)

    rules = IgnoreRules(root)
    files = iter_project_files(
        root,
        ignore=rules,
        max_files=max_files or 4000,
        max_file_kb=settings.max_file_kb,
    )
    current: set[str] = set()
    total_chunks = 0

    for path in files:
        rel = path.relative_to(root).as_posix()
        current.add(rel)
        try:
            stat = path.stat()
            data = path.read_bytes()
        except OSError as exc:
            report.skipped += 1
            report.errors.append(f"{rel}: {exc}")
            continue
        digest = sha256_bytes(data)
        existing = store.get_document(rel)
        if existing and existing.sha256 == digest and not force:
            if store.chunk_count(existing.id) > 0:
                report.unchanged += 1
                continue

        try:
            text = read_text_file(path, max_bytes=settings.max_file_kb * 1024)
        except (ValueError, OSError) as exc:
            report.skipped += 1
            if store.delete_document(rel):
                report.removed += 1
            store.record_error(rel, str(exc))
            continue

        language = detect_language(path)
        chunks = chunk_file(
            text,
            language=language,
            max_chars=settings.chunk_chars,
            overlap_chars=settings.chunk_overlap,
        )
        if not chunks:
            report.skipped += 1
            # The file changed but has no retrievable text: drop the old chunks
            # instead of serving content that no longer exists on disk.
            if store.delete_document(rel):
                report.removed += 1
            continue

        try:
            vectors: list[list[float]] = []
            for start in range(0, len(chunks), settings.index_batch):
                batch = chunks[start : start + settings.index_batch]
                vectors.extend(embedder.embed([chunk.content for chunk in batch]))
        except Exception as exc:  # embedding backend failure is per-file
            report.skipped += 1
            store.delete_document(rel)
            store.record_error(rel, str(exc))
            report.errors.append(f"{rel}: {exc}")
            continue

        if len(vectors) != len(chunks):
            report.skipped += 1
            store.record_error(rel, "embedding count mismatch")
            continue

        document_id = store.upsert_document(
            rel,
            language=language,
            size_bytes=stat.st_size,
            mtime=stat.st_mtime,
            sha256=digest,
        )
        store.replace_chunks(
            document_id, list(zip(chunks, vectors, strict=True)), provider=embedder.name
        )
        total_chunks += len(chunks)
        report.dim = len(vectors[0]) if vectors else report.dim
        if existing:
            report.updated += 1
        else:
            report.added += 1

    for stale in store.document_paths() - current:
        if store.delete_document(stale):
            report.removed += 1

    report.chunks = total_chunks
    report.seconds = round(time.perf_counter() - started, 2)
    return report
