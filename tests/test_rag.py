"""RAG: code-aware chunking, SQLite vector store and citation-carrying retrieval."""

from __future__ import annotations

import pytest

from devai.llm.embeddings import HashingEmbeddingProvider
from devai.rag.chunker import chunk_file
from devai.rag.retriever import Retriever
from devai.rag.store import VectorStore

SAMPLE = '''"""Module docstring."""

import os


def load(paths):
    """Read every file."""
    return [open(p).read() for p in paths]


class Cache:
    """Tiny cache."""

    def get(self, key):
        return None

    def put(self, key, value):
        self._data[key] = value
'''

SCOPE = "/tmp/project"


def test_python_chunks_keep_functions_whole():
    chunks = chunk_file(SAMPLE, language="Python", max_chars=1400, overlap_chars=80)

    symbols = {chunk.symbol for chunk in chunks}
    assert "load" in symbols
    assert "Cache" in symbols
    for chunk in chunks:
        assert chunk.start_line >= 1
        assert chunk.end_line >= chunk.start_line
        assert chunk.content.strip()
        assert chunk.citation("a.py").startswith("a.py:")


def test_large_block_is_split_with_windows():
    source = "def big():\n" + "\n".join(f"    x{i} = {i}" for i in range(400)) + "\n"
    chunks = chunk_file(source, language="Python", max_chars=300, overlap_chars=40)
    assert len(chunks) > 1
    assert [chunk.ordinal for chunk in chunks] == list(range(len(chunks)))


def test_chunk_file_ignores_blank_input():
    assert chunk_file("   \n\n", language="Python") == []


def test_markdown_chunks_follow_headings():
    text = "# Title\n\nintro\n\n## Usage\n\nrun it\n\n## Install\n\npip install\n"
    chunks = chunk_file(text, language="Markdown", max_chars=1400, overlap_chars=0)
    assert [chunk.symbol for chunk in chunks] == ["Title", "Usage", "Install"]


@pytest.fixture()
def store(tmp_path):
    store = VectorStore(tmp_path / "vectors.db", scope=SCOPE)
    embedder = HashingEmbeddingProvider(dim=128)
    chunks = chunk_file(SAMPLE, language="Python", max_chars=1400, overlap_chars=80)
    document_id = store.upsert_document(
        "src/app.py", language="Python", size_bytes=len(SAMPLE), mtime=1.0, sha256="abc"
    )
    vectors = embedder.embed([chunk.content for chunk in chunks])
    store.replace_chunks(
        document_id, list(zip(chunks, vectors, strict=True)), provider=embedder.name
    )
    yield store, embedder
    store.close()


def test_store_roundtrip_and_stats(store):
    store, embedder = store
    assert store.get_document("src/app.py") is not None
    stats = store.stats()
    assert stats.documents == 1
    assert stats.chunks >= 3
    assert stats.embedded == stats.chunks
    assert stats.dim == 128
    assert embedder.name in stats.providers


def test_search_ranks_matching_chunk_first(store):
    store, embedder = store
    query = embedder.embed(["def load paths read file"])[0]
    hits = store.search(query, limit=3)
    assert hits
    assert hits[0].path == "src/app.py"
    assert "load" in hits[0].content
    assert hits[0].score >= hits[-1].score


def test_store_is_scoped_per_root(store):
    store, embedder = store
    other = VectorStore(store.db_path, scope="/tmp/other")
    try:
        assert other.document_paths() == set()
        assert other.search(embedder.embed(["load"])[0]) == []
        assert other.stats().documents == 0
    finally:
        other.close()


def test_delete_document_removes_its_chunks(store):
    store, _ = store
    assert store.delete_document("src/app.py") is True
    assert store.document_paths() == set()
    assert store.stats().chunks == 0
    assert store.delete_document("missing.py") is False


def test_lexical_search_works_without_embeddings(store):
    store, _ = store
    hits = store.lexical_search("Cache put")
    assert hits
    assert all(hit.path == "src/app.py" for hit in hits)


def test_retriever_returns_citations(store):
    store, embedder = store
    retriever = Retriever(store, embedder)
    result = retriever.search("load files", limit=2)
    assert result.hits
    assert result.citations() == [hit.citation for hit in result.hits]
    assert ":" in result.citations()[0]
    assert not result.used_lexical_fallback

    context, _ = retriever.context_block("load files", limit=2)
    assert "--- src/app.py:" in context


def test_retriever_falls_back_to_lexical(store):
    store, _ = store

    class BrokenEmbedder:
        name = "broken"

        def embed(self, texts):
            raise RuntimeError("model not installed")

    result = Retriever(store, BrokenEmbedder()).search("Cache", limit=2)
    assert result.used_lexical_fallback is True
    assert result.hits


def test_context_block_resolves_default_limit(store):
    # Regression: omitting ``limit`` crashed on max_tokens // limit.
    store, embedder = store
    context, result = Retriever(store, embedder).context_block("load files", max_tokens=600)
    assert result.hits
    assert context


def test_retriever_handles_empty_query(store):
    store, embedder = store
    result = Retriever(store, embedder).search("   ")
    assert result.hits == []


def test_same_relative_path_in_two_projects_keeps_both(tmp_path):
    """Regression: ``path`` alone was unique, so indexing project B moved A's rows."""
    from devai.rag.indexer import index_project
    from devai.rag.store import VectorStore

    project_a = tmp_path / "a"
    project_b = tmp_path / "b"
    for root in (project_a, project_b):
        root.mkdir()
        (root / "app.py").write_text("def alpha():\n    return 1\n", encoding="utf-8")
    (project_b / "app.py").write_text("def beta():\n    return 2\n", encoding="utf-8")
    db = tmp_path / "vectors.db"
    embedder = HashingEmbeddingProvider(dim=64)

    with VectorStore(db, scope=str(project_a)) as store:
        index_project(project_a, store=store, embedder=embedder)
    with VectorStore(db, scope=str(project_b)) as store:
        index_project(project_b, store=store, embedder=embedder)

    with VectorStore(db, scope=str(project_a)) as store:
        assert store.document_paths() == {"app.py"}
        assert store.search(embedder.embed(["alpha"])[0], limit=3)
    with VectorStore(db, scope=str(project_b)) as store:
        assert store.document_paths() == {"app.py"}
        hits = store.search(embedder.embed(["beta"])[0], limit=3)
        assert hits and "beta" in hits[0].content


def test_index_drops_chunks_when_a_file_becomes_unreadable(tmp_path):
    from devai.rag.indexer import index_project
    from devai.rag.store import VectorStore

    (tmp_path / "notes.md").write_text("# Notes\n\nsome text\n", encoding="utf-8")
    embedder = HashingEmbeddingProvider(dim=64)
    with VectorStore(tmp_path / "vectors.db", scope=str(tmp_path)) as store:
        first = index_project(tmp_path, store=store, embedder=embedder)
        assert first.added == 1
        assert store.document_paths() == {"notes.md"}

        (tmp_path / "notes.md").write_bytes(b"\x00\x01\x02binary")
        second = index_project(tmp_path, store=store, embedder=embedder)

        assert second.removed == 1
        assert store.document_paths() == set()
        assert store.lexical_search("some text") == []


def test_window_chunks_overlap_on_a_boundary():
    source = "\n".join(f"value_{index} = {index}" for index in range(60)) + "\n"
    chunks = chunk_file(source, language="text", max_chars=120, overlap_chars=20)
    assert len(chunks) > 1
    for earlier, later in zip(chunks, chunks[1:], strict=False):
        assert earlier.end_line >= later.start_line
