-- DevAI schema (SQLite). Idempotent: safe to run on every start.
-- Applied by devai.db.connection.init_db(); PRAGMA user_version tracks the version.

CREATE TABLE IF NOT EXISTS schema_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- ---------------------------------------------------------------- memory ----
CREATE TABLE IF NOT EXISTS conversations (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    project_path TEXT NOT NULL DEFAULT '',
    title        TEXT NOT NULL DEFAULT 'untitled',
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS messages (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role            TEXT NOT NULL,
    content         TEXT NOT NULL,
    tokens          INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
CREATE INDEX IF NOT EXISTS idx_messages_conversation ON messages(conversation_id, id);

CREATE TABLE IF NOT EXISTS project_memory (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    project_path TEXT NOT NULL,
    key          TEXT NOT NULL,
    value        TEXT NOT NULL,
    kind         TEXT NOT NULL DEFAULT 'fact',
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    UNIQUE (project_path, key)
);

CREATE TABLE IF NOT EXISTS knowledge (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    topic      TEXT NOT NULL,
    content    TEXT NOT NULL,
    source     TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
CREATE INDEX IF NOT EXISTS idx_knowledge_topic ON knowledge(topic);

-- ------------------------------------------------------------------- RAG ----
CREATE TABLE IF NOT EXISTS documents (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    path       TEXT NOT NULL,
    root       TEXT NOT NULL DEFAULT '',
    language   TEXT NOT NULL DEFAULT 'text',
    size_bytes INTEGER NOT NULL DEFAULT 0,
    mtime      REAL NOT NULL DEFAULT 0,
    sha256     TEXT NOT NULL DEFAULT '',
    indexed_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    -- One relative path exists in every project, so the key includes the root.
    UNIQUE(root, path)
);
CREATE INDEX IF NOT EXISTS idx_documents_root ON documents(root);

CREATE TABLE IF NOT EXISTS chunks (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id        INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    ordinal            INTEGER NOT NULL,
    kind               TEXT NOT NULL DEFAULT 'code',
    symbol             TEXT NOT NULL DEFAULT '',
    start_line         INTEGER NOT NULL DEFAULT 0,
    end_line           INTEGER NOT NULL DEFAULT 0,
    content            TEXT NOT NULL,
    tokens             INTEGER NOT NULL DEFAULT 0,
    embedding          BLOB,
    embedding_provider TEXT NOT NULL DEFAULT '',
    dim                INTEGER NOT NULL DEFAULT 0,
    UNIQUE (document_id, ordinal)
);
CREATE INDEX IF NOT EXISTS idx_chunks_document ON chunks(document_id);

CREATE TABLE IF NOT EXISTS index_errors (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    path       TEXT NOT NULL,
    error      TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- --------------------------------------------------------------- security ----
CREATE TABLE IF NOT EXISTS audit_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    actor      TEXT NOT NULL DEFAULT 'agent',
    action     TEXT NOT NULL,
    tool       TEXT NOT NULL DEFAULT '',
    permission TEXT NOT NULL DEFAULT '',
    path       TEXT NOT NULL DEFAULT '',
    command    TEXT NOT NULL DEFAULT '',
    allowed    INTEGER NOT NULL DEFAULT 1,
    reason     TEXT NOT NULL DEFAULT '',
    detail     TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts);

CREATE TABLE IF NOT EXISTS snapshots (
    id         TEXT PRIMARY KEY,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    reason     TEXT NOT NULL DEFAULT '',
    root       TEXT NOT NULL DEFAULT '',
    path       TEXT NOT NULL DEFAULT '',
    files      TEXT NOT NULL DEFAULT '[]'
);
