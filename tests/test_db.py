"""Database bootstrap: schema is created once and re-running is safe."""

from __future__ import annotations

from devai.db.connection import SCHEMA_VERSION, connect, current_version, init_db, open_db

EXPECTED_TABLES = {
    "conversations",
    "messages",
    "project_memory",
    "knowledge",
    "documents",
    "chunks",
    "audit_log",
    "snapshots",
    "index_errors",
    "schema_meta",
}


def _tables(conn) -> set[str]:
    return {
        str(row[0])
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }


def test_open_db_creates_schema(tmp_path):
    conn = open_db(tmp_path / "devai.db")
    try:
        assert EXPECTED_TABLES <= _tables(conn)
        assert current_version(conn) == SCHEMA_VERSION
    finally:
        conn.close()


def test_init_db_is_idempotent(tmp_path):
    db = tmp_path / "devai.db"
    conn = connect(db)
    try:
        init_db(conn)
        init_db(conn)
        assert current_version(conn) == SCHEMA_VERSION
        rows = conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchall()
        assert [row[0] for row in rows] == [str(SCHEMA_VERSION)]
    finally:
        conn.close()


def test_wal_mode_and_foreign_keys(tmp_path):
    conn = open_db(tmp_path / "devai.db")
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    finally:
        conn.close()


def test_documents_have_root_scope_column(tmp_path):
    conn = open_db(tmp_path / "devai.db")
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(documents)").fetchall()}
        assert "root" in columns
        conn.execute(
            "INSERT INTO documents(path, root, language, size_bytes, mtime, sha256)"
            " VALUES ('a.py', '/proj', 'Python', 3, 0, 'x')"
        )
        conn.commit()
        assert conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 1
    finally:
        conn.close()


def test_cascade_delete_removes_chunks(tmp_path):
    conn = open_db(tmp_path / "devai.db")
    try:
        conn.execute(
            "INSERT INTO documents(id, path, root, language, size_bytes, mtime, sha256)"
            " VALUES (1, 'a.py', '/proj', 'Python', 3, 0, 'x')"
        )
        conn.execute(
            "INSERT INTO chunks(document_id, ordinal, content, tokens) VALUES (1, 0, 'x', 1)"
        )
        conn.commit()
        conn.execute("DELETE FROM documents WHERE id = 1")
        conn.commit()
        assert conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 0
    finally:
        conn.close()
