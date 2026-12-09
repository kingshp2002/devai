"""Memory layers: conversation history budget, project facts, knowledge notes."""

from __future__ import annotations

from devai.memory.store import MemoryStore


def test_conversation_roundtrip(tmp_path):
    with MemoryStore(tmp_path / "mem.db") as memory:
        conv = memory.conversations.create(project_path="/proj", title="fix bug")
        memory.conversations.add(conv, "user", "why is it slow?")
        memory.conversations.add(conv, "assistant", "the file is opened in the loop")

        latest = memory.conversations.latest("/proj")
        assert latest is not None and latest.id == conv
        assert latest.title == "fix bug"
        messages = memory.conversations.messages(conv)
        assert [m["role"] for m in messages] == ["user", "assistant"]
        assert memory.conversations.list()[0].id == conv


def test_conversation_is_scoped_by_project(tmp_path):
    with MemoryStore(tmp_path / "mem.db") as memory:
        memory.conversations.create(project_path="/a", title="a")
        assert memory.conversations.latest("/b") is None


def test_recent_messages_respect_token_budget(tmp_path):
    with MemoryStore(tmp_path / "mem.db") as memory:
        conv = memory.conversations.create(project_path="/proj")
        for index in range(10):
            memory.conversations.add(conv, "user", f"message {index} " + "x" * 400)

        budget = memory.conversations.recent_chat_messages(conv, max_tokens=200)
        assert 0 < len(budget) < 10
        assert budget[-1].content.startswith("message 9")


def test_delete_conversation(tmp_path):
    with MemoryStore(tmp_path / "mem.db") as memory:
        conv = memory.conversations.create(project_path="/proj")
        assert memory.conversations.delete(conv) is True
        assert memory.conversations.get(conv) is None
        assert memory.conversations.delete(conv) is False


def test_project_memory_upsert_and_prompt(tmp_path):
    with MemoryStore(tmp_path / "mem.db") as memory:
        memory.project.set("/proj", "test_command", "pytest -q")
        memory.project.set("/proj", "test_command", "pytest -q tests")
        memory.project.set("/proj", "style", "ruff, 100 cols")

        assert memory.project.get("/proj", "test_command") == "pytest -q tests"
        assert memory.project.get("/other", "test_command") is None
        facts = memory.project.all("/proj")
        assert facts["style"] == "ruff, 100 cols"
        prompt = memory.project.as_prompt("/proj")
        assert "test_command: pytest -q tests" in prompt
        assert memory.project.as_prompt("/empty") == ""
        assert memory.project.delete("/proj", "style") is True
        assert memory.project.delete("/proj", "style") is False


def test_knowledge_memory_search_and_count(tmp_path):
    with MemoryStore(tmp_path / "mem.db") as memory:
        memory.knowledge.add("sqlite-wal", "WAL mode lets readers and writers coexist")
        memory.knowledge.add("ollama-rss", "the runner holds the model weights")

        assert memory.knowledge.count() == 2
        hits = memory.knowledge.search("sqlite", limit=5)
        assert len(hits) == 1
        assert hits[0]["topic"] == "sqlite-wal"
        assert memory.knowledge.search("a") == []
