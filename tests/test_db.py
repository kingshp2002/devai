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


def test_v1_document_table_is_migrated_to_a_root_scoped_key(tmp_path):
    """A released v1 database has ``path UNIQUE``; opening it must rebuild the key."""
    import sqlite3

    from devai.db.connection import SCHEMA_VERSION, current_version, open_db

    db_path = tmp_path / "old.db"
    raw = sqlite3.connect(db_path)
    raw.executescript(
        """
        CREATE TABLE documents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            path TEXT NOT NULL UNIQUE,
            root TEXT NOT NULL DEFAULT '',
            language TEXT NOT NULL DEFAULT 'text',
            size_bytes INTEGER NOT NULL DEFAULT 0,
            mtime REAL NOT NULL DEFAULT 0,
            sha256 TEXT NOT NULL DEFAULT '',
            indexed_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
        );
        CREATE TABLE chunks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
            ordinal INTEGER NOT NULL,
            kind TEXT NOT NULL DEFAULT 'code',
            symbol TEXT NOT NULL DEFAULT '',
            start_line INTEGER NOT NULL DEFAULT 0,
            end_line INTEGER NOT NULL DEFAULT 0,
            content TEXT NOT NULL DEFAULT '',
            tokens INTEGER NOT NULL DEFAULT 0,
            embedding BLOB,
            embedding_provider TEXT NOT NULL DEFAULT '',
            dim INTEGER NOT NULL DEFAULT 0,
            UNIQUE(document_id, ordinal)
        );
        INSERT INTO documents(path, root, language, sha256)
            VALUES ('app.py', '/p/one', 'Python', 'x');
        INSERT INTO chunks(document_id, ordinal, content) VALUES (1, 0, 'VALUE = 1');
        PRAGMA user_version = 1;
        """
    )
    raw.commit()
    raw.close()

    conn = open_db(db_path)
    try:
        assert current_version(conn) == SCHEMA_VERSION
        assert conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 1
        assert conn.execute("SELECT content FROM chunks").fetchone()[0] == "VALUE = 1"
        # The new key allows the same relative path under a second root.
        conn.execute(
            "INSERT INTO documents(path, root, language, sha256)"
            " VALUES ('app.py', '/p/two', 'Python', 'y')"
        )
        conn.commit()
        roots = {row[0] for row in conn.execute("SELECT root FROM documents")}
        assert roots == {"/p/one", "/p/two"}
    finally:
        conn.close()
