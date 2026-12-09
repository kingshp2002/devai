"""Three memory layers, all project-scoped and persistent in SQLite.

1. **Conversation memory** — the running chat, trimmed to a token budget.
2. **Project memory** — durable facts about this codebase (conventions,
   commands, decisions) that should survive restarts.
3. **Knowledge memory** — reusable technical notes (how X works, past fixes).

Everything is scoped by ``project_path`` except global knowledge, so opening a
different project never leaks another project's assumptions into the prompt.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from devai.db.connection import open_db
from devai.llm.base import ChatMessage
from devai.utils.tokens import estimate_tokens, truncate_to_tokens


@dataclass(slots=True)
class Conversation:
    id: int
    title: str
    project_path: str
    created_at: str
    updated_at: str


class ConversationMemory:
    """Messages of a chat, with budget-aware history selection."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def create(self, *, project_path: str = "", title: str = "untitled") -> int:
        cursor = self.conn.execute(
            "INSERT INTO conversations(project_path, title) VALUES (?, ?)",
            (project_path, title[:200]),
        )
        self.conn.commit()
        return int(cursor.lastrowid or 0)

    def latest(self, project_path: str) -> Conversation | None:
        row = self.conn.execute(
            "SELECT * FROM conversations WHERE project_path = ? ORDER BY id DESC LIMIT 1",
            (project_path,),
        ).fetchone()
        return self._row(row) if row else None

    def get(self, conversation_id: int) -> Conversation | None:
        row = self.conn.execute(
            "SELECT * FROM conversations WHERE id = ?", (conversation_id,)
        ).fetchone()
        return self._row(row) if row else None

    def list(self, limit: int = 10) -> list[Conversation]:
        rows = self.conn.execute(
            "SELECT * FROM conversations ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [self._row(row) for row in rows]

    def add(self, conversation_id: int, role: str, content: str) -> int:
        tokens = estimate_tokens(content)
        cursor = self.conn.execute(
            "INSERT INTO messages(conversation_id, role, content, tokens) VALUES (?, ?, ?, ?)",
            (conversation_id, role, content, tokens),
        )
        self.conn.execute(
            "UPDATE conversations SET updated_at = strftime('%Y-%m-%dT%H:%M:%SZ','now')"
            " WHERE id = ?",
            (conversation_id,),
        )
        self.conn.commit()
        return int(cursor.lastrowid or 0)

    def messages(self, conversation_id: int, limit: int = 200) -> list[dict[str, object]]:
        rows = self.conn.execute(
            "SELECT role, content, tokens, created_at FROM messages"
            " WHERE conversation_id = ? ORDER BY id DESC LIMIT ?",
            (conversation_id, limit),
        ).fetchall()
        return [dict(row) for row in reversed(rows)]

    def recent_chat_messages(
        self, conversation_id: int, *, max_tokens: int = 2000, limit: int = 60
    ) -> list[ChatMessage]:
        """Newest messages that fit the budget, oldest-first for the prompt."""
        rows = self.messages(conversation_id, limit=limit)
        selected: list[ChatMessage] = []
        used = 0
        for row in reversed(rows):
            cost = estimate_tokens(str(row["content"]))
            if used + cost > max_tokens:
                break
            selected.append(ChatMessage(str(row["role"]), str(row["content"])))
            used += cost
        return list(reversed(selected))

    def delete(self, conversation_id: int) -> bool:
        cursor = self.conn.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,))
        self.conn.commit()
        return bool(cursor.rowcount)

    @staticmethod
    def _row(row: sqlite3.Row) -> Conversation:
        return Conversation(
            id=int(row["id"]),
            title=str(row["title"]),
            project_path=str(row["project_path"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )


class ProjectMemory:
    """Durable, keyed facts about one project."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def set(self, project_path: str, key: str, value: str, *, kind: str = "fact") -> None:
        self.conn.execute(
            "INSERT INTO project_memory(project_path, key, value, kind) VALUES (?, ?, ?, ?)"
            " ON CONFLICT(project_path, key) DO UPDATE SET value=excluded.value,"
            " kind=excluded.kind, updated_at=strftime('%Y-%m-%dT%H:%M:%SZ','now')",
            (project_path, key.strip()[:200], value[:8000], kind),
        )
        self.conn.commit()

    def get(self, project_path: str, key: str) -> str | None:
        row = self.conn.execute(
            "SELECT value FROM project_memory WHERE project_path = ? AND key = ?",
            (project_path, key),
        ).fetchone()
        return str(row["value"]) if row else None

    def all(self, project_path: str) -> dict[str, str]:
        rows = self.conn.execute(
            "SELECT key, value FROM project_memory WHERE project_path = ? ORDER BY key",
            (project_path,),
        ).fetchall()
        return {str(row["key"]): str(row["value"]) for row in rows}

    def delete(self, project_path: str, key: str) -> bool:
        cursor = self.conn.execute(
            "DELETE FROM project_memory WHERE project_path = ? AND key = ?",
            (project_path, key),
        )
        self.conn.commit()
        return bool(cursor.rowcount)

    def as_prompt(self, project_path: str, *, max_tokens: int = 400) -> str:
        facts = self.all(project_path)
        if not facts:
            return ""
        lines = [f"- {key}: {value}" for key, value in facts.items()]
        return truncate_to_tokens("\n".join(lines), max_tokens)


class KnowledgeMemory:
    """Reusable technical notes, independent of any single project."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def add(self, topic: str, content: str, *, source: str = "") -> int:
        cursor = self.conn.execute(
            "INSERT INTO knowledge(topic, content, source) VALUES (?, ?, ?)",
            (topic.strip()[:200], content[:8000], source[:500]),
        )
        self.conn.commit()
        return int(cursor.lastrowid or 0)

    def search(self, query: str, *, limit: int = 5) -> list[dict[str, object]]:
        tokens = [t for t in query.split() if len(t) > 2][:6]
        if not tokens:
            return []
        clause = " OR ".join("(topic LIKE ? OR content LIKE ?)" for _ in tokens)
        params: list[object] = []
        for token in tokens:
            params.extend([f"%{token}%", f"%{token}%"])
        rows = self.conn.execute(
            f"SELECT id, topic, content, source, created_at FROM knowledge WHERE {clause}"
            " ORDER BY id DESC LIMIT ?",
            [*params, limit],
        ).fetchall()
        return [dict(row) for row in rows]

    def count(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM knowledge").fetchone()[0])


class MemoryStore:
    """Facade over the three layers sharing one connection."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else None
        self.conn = open_db(self.db_path)
        self.conversations = ConversationMemory(self.conn)
        self.project = ProjectMemory(self.conn)
        self.knowledge = KnowledgeMemory(self.conn)

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> MemoryStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()
