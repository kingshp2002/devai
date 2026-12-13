"""SQLite access for DevAI.

One local file, WAL mode, foreign keys on, and a versioned schema.  WAL keeps
reads from blocking the agent's writes and costs no extra dependency.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from devai.config import PROJECT_ROOT, Settings, get_settings

SCHEMA_PATH = Path(__file__).with_name("schema.sql")
SCHEMA_VERSION = 2
DEFAULT_DB_NAME = "devai.db"


def default_db_path(settings: Settings | None = None) -> Path:
    """``data/db/devai.db`` unless ``DEVAI_DB_PATH`` points elsewhere."""
    settings = settings or get_settings()
    override = getattr(settings, "db_path", None)
    if override:
        path = Path(override).expanduser()
        return path if path.is_absolute() else PROJECT_ROOT / path
    return settings.data_path / "db" / DEFAULT_DB_NAME


def connect(db_path: Path | str | None = None, *, readonly: bool = False) -> sqlite3.Connection:
    """Open a connection with the PRAGMAs DevAI relies on."""
    path = Path(db_path) if db_path is not None else default_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if readonly:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10.0)
    else:
        conn = sqlite3.connect(path, timeout=10.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    if not readonly:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
    return conn


@contextmanager
def session(db_path: Path | str | None = None) -> Iterator[sqlite3.Connection]:
    """Connection that commits on success and always closes."""
    conn = connect(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def current_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def init_db(conn: sqlite3.Connection, *, target: int = SCHEMA_VERSION) -> int:
    """Apply the schema (idempotent) and stamp ``user_version``.

    Re-running is safe: every statement is ``CREATE ... IF NOT EXISTS``.  Future
    versions add real migrations in :data:`MIGRATIONS`.
    """
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    _ensure_columns(conn)
    _migrate_document_key(conn)
    version = current_version(conn)
    for step in range(version + 1, target + 1):
        for statement in MIGRATIONS.get(step, ()):
            conn.execute(statement)
    if version < target:
        conn.execute(f"PRAGMA user_version = {target}")
    conn.execute(
        "INSERT INTO schema_meta(key, value) VALUES('schema_version', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (str(target),),
    )
    conn.commit()
    return target


# version -> extra statements needed when upgrading *to* that version.
MIGRATIONS: dict[int, tuple[str, ...]] = {}

#: Tables whose rows live longer than one indexing run; see :func:`_migrate_document_key`.
_DOCUMENTS_DDL = """
CREATE TABLE documents_new (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    path       TEXT NOT NULL,
    root       TEXT NOT NULL DEFAULT '',
    language   TEXT NOT NULL DEFAULT 'text',
    size_bytes INTEGER NOT NULL DEFAULT 0,
    mtime      REAL NOT NULL DEFAULT 0,
    sha256     TEXT NOT NULL DEFAULT '',
    indexed_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    UNIQUE(root, path)
);
"""

#: Columns added after the first release; ``CREATE TABLE IF NOT EXISTS`` cannot
#: add them to an existing file, so they are checked explicitly.
_ADDED_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("documents", "root", "TEXT NOT NULL DEFAULT ''"),
)


def _ensure_columns(conn: sqlite3.Connection) -> None:
    for table, column, ddl in _ADDED_COLUMNS:
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


def _migrate_document_key(conn: sqlite3.Connection) -> None:
    """Rebuild ``documents`` when its key is path-only (schema version 1).

    Version 1 made ``path`` unique on its own, so indexing a second project
    silently moved the first project's rows to the new root.  The table is
    rebuilt with ``UNIQUE(root, path)``; ids are kept, so ``chunks`` still point
    at the right document.
    """
    path_only = False
    for index in conn.execute("PRAGMA index_list(documents)").fetchall():
        if not index["unique"]:
            continue
        columns = [
            row["name"]
            for row in conn.execute(f"PRAGMA index_info({index['name']})").fetchall()
        ]
        if columns == ["path"]:
            path_only = True
            break
    if not path_only:
        return
    conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.executescript(
            _DOCUMENTS_DDL
            + "INSERT INTO documents_new (id, path, root, language, size_bytes, mtime, sha256,"
            " indexed_at) SELECT id, path, root, language, size_bytes, mtime, sha256,"
            " indexed_at FROM documents;"
            "DROP TABLE documents;"
            "ALTER TABLE documents_new RENAME TO documents;"
            "CREATE INDEX IF NOT EXISTS idx_documents_root ON documents(root);"
        )
    finally:
        conn.commit()
        conn.execute("PRAGMA foreign_keys = ON")


def open_db(db_path: Path | str | None = None) -> sqlite3.Connection:
    """Convenience: connect + migrate in one call."""
    conn = connect(db_path)
    init_db(conn)
    return conn
