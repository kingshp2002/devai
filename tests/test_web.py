"""Local web interface: API, approvals, streaming, security and rollback."""

from __future__ import annotations

import codecs
import json
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

import pytest

from devai.config import Settings
from devai.llm.base import GenerationResult
from devai.web.app import MAX_FILE_BYTES, WebApp, WebError
from devai.web.server import create_server


@dataclass
class FakeProvider:
    """Stands in for Ollama: deterministic replies, no network, no RAM."""

    replies: list[str]
    model: str = "fake"
    calls: int = 0
    stream_words: bool = True

    def _next(self) -> str:
        index = min(self.calls, len(self.replies) - 1)
        self.calls += 1
        return self.replies[index]

    def chat(self, messages, *, model=None, options=None, on_token=None, fmt=None, **_):
        text = self._next()
        if on_token is not None and self.stream_words:
            for word in text.split(" "):
                on_token(word + " ")
        return GenerationResult(
            text=text, model=self.model, prompt_tokens=10, completion_tokens=5
        )

    def version(self) -> str:
        return "fake-0.0"

    def model_names(self) -> list[str]:
        return [self.model]

    def running_models(self) -> list[dict]:
        return []

    def is_running(self) -> bool:
        return True

    def close(self) -> None:
        return None


def _project(tmp_path):
    (tmp_path / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (tmp_path / "test_app.py").write_text(
        "from app import VALUE\n\n\ndef test_value():\n    assert VALUE == 2\n",
        encoding="utf-8",
    )
    return tmp_path


def _edit_reply(value: int = 2) -> str:
    return json.dumps(
        {
            "summary": "update the value",
            "edits": [{"path": "app.py", "action": "write", "content": f"VALUE = {value}\n"}],
        }
    )


def _settings(tmp_path) -> Settings:
    settings = Settings(
        workspace_roots=str(tmp_path),
        data_dir=tmp_path / "data",
        model="fake",
        require_confirmation=True,
        context_budget_tokens=800,
    )
    settings.ensure_dirs()
    return settings


@pytest.fixture()
def server(tmp_path):
    (tmp_path / "proj").mkdir()
    project = _project(tmp_path / "proj")
    app = WebApp(
        settings=_settings(project),
        project_root=project,
        provider=FakeProvider(["set VALUE to 2", _edit_reply()]),
        auto_index=False,
    )
    httpd = create_server(app, port=0)
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.1})
    thread.daemon = True
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        yield base, app, project
    finally:
        httpd.shutdown()
        httpd.server_close()
        app.close()
        thread.join(timeout=5)


def _call(base: str, method: str, path: str, body: dict | None = None, origin: str | None = None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(base + path, data=data, method=method)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    if origin:
        request.add_header("Origin", origin)
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.status, json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode())


def _wait_for(predicate, *, timeout: float = 15.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError("condition not met before timeout")


def _finish_task(base: str, task_id: str, *, approve: bool = True, timeout: float = 45.0):
    """Answer each approval request (EXEC for baseline tests, WRITE for the edit).

    The deadline is wall-clock, not a loop count: a loaded machine makes the two
    pytest runs slower, and that must not be reported as a stuck task.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = _call(base, "GET", f"/api/tasks/{task_id}")[1]
        if state["status"] not in {"queued", "running"}:
            return state
        approvals = _call(base, "GET", "/api/approvals")[1]["approvals"]
        for approval in approvals:
            _call(
                base,
                "POST",
                f"/api/approvals/{approval['id']}",
                {"approve": approve},
            )
        time.sleep(0.05)
    raise AssertionError("task did not finish before timeout")


def test_status_reports_connection_model_and_ram(server):
    base, _, project = server
    status, payload = _call(base, "GET", "/api/status")

    assert status == 200
    assert payload["ollama"]["running"] is True
    assert payload["ollama"]["version"] == "fake-0.0"
    assert payload["model"]["name"] == "fake"
    assert payload["project"]["root"] == str(project)
    assert payload["ram"]["total_mb"] > 0
    assert payload["agent"]["status"] == "idle"
    assert "recent_tasks" in payload


def test_project_selection_and_traversal_guard(server, tmp_path):
    base, app, _ = server
    other = tmp_path / "other"
    other.mkdir()
    (other / "keep.txt").write_text("hello", encoding="utf-8")

    status, payload = _call(base, "POST", "/api/project", {"path": str(other)})
    assert status == 200
    assert payload["root"] == str(other)

    status, payload = _call(base, "GET", "/api/file?path=keep.txt")
    assert status == 200 and payload["content"] == "hello"

    status, payload = _call(base, "GET", "/api/file?path=../../etc/passwd")
    assert status == 403
    assert "escapes" in payload["error"]

    status, _ = _call(base, "POST", "/api/project", {"path": "relative/path"})
    assert status == 422
    status, _ = _call(base, "POST", "/api/project", {"path": str(tmp_path / "missing")})
    assert status == 404


def test_project_tree_and_file_are_lazy(server):
    base, _, project = server
    (project / "sub").mkdir()
    (project / "sub" / "deep.py").write_text("DEEP = 1\n", encoding="utf-8")
    (project / ".env").write_text("SECRET=1\n", encoding="utf-8")

    status, payload = _call(base, "GET", "/api/tree")
    assert status == 200
    names = {entry["name"] for entry in payload["entries"]}
    assert "app.py" in names and "sub" in names
    assert ".env" not in names

    status, payload = _call(base, "GET", "/api/tree?path=sub")
    assert [entry["name"] for entry in payload["entries"]] == ["deep.py"]

    status, payload = _call(base, "GET", "/api/file?path=sub/deep.py")
    assert status == 200 and payload["content"] == "DEEP = 1"

    status, _ = _call(base, "GET", "/api/file?path=.env")
    assert status == 403

    status, _ = _call(base, "GET", "/api/tree?path=../")
    assert status == 403


def test_search_uses_project_index(server):
    base, _, _ = server
    status, payload = _call(base, "GET", "/api/search?q=VALUE")

    assert status == 200
    assert payload["count"] >= 1
    assert any(match["path"] == "app.py" for match in payload["matches"])


def test_task_requires_and_accepts_approval_then_rolls_back(server):
    base, app, project = server
    status, task = _call(base, "POST", "/api/tasks", {"task": "set VALUE to 2"})
    assert status == 202 and task["status"] in {"queued", "running"}
    task_id = task["id"]

    approval = _wait_for(lambda: _call(base, "GET", "/api/approvals")[1]["approvals"])
    assert approval[0]["task_id"] == task_id
    assert approval[0]["permission"] in {"write", "exec"}

    status, _ = _call(base, "POST", f"/api/approvals/{approval[0]['id']}", {"approve": True})
    assert status == 200

    done = _finish_task(base, task_id)
    assert done["status"] == "done", done["error"]
    assert done["files_changed"] == ["app.py"]
    assert (project / "app.py").read_text(encoding="utf-8") == "VALUE = 2\n"
    assert done["checkpoint"]

    history = _call(base, "GET", "/api/tasks")[1]["tasks"]
    assert history[0]["id"] == task_id
    assert history[0]["files_changed"] == ["app.py"]

    status, rollback = _call(base, "POST", f"/api/tasks/{task_id}/rollback", {})
    assert status == 200
    assert rollback["restored"] == ["app.py"]
    assert (project / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"


def test_rejecting_the_approval_writes_nothing(server):
    base, app, project = server
    _, task = _call(base, "POST", "/api/tasks", {"task": "set VALUE to 2"})
    _wait_for(lambda: _call(base, "GET", "/api/approvals")[1]["approvals"])

    finished = _finish_task(base, task["id"], approve=False)
    assert finished["status"] in {"denied", "failed"}
    assert (project / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"


def test_task_events_stream_reports_steps(server):
    base, _, _ = server
    _, task = _call(base, "POST", "/api/tasks", {"task": "set VALUE to 2"})
    _wait_for(lambda: _call(base, "GET", "/api/approvals")[1]["approvals"])
    _finish_task(base, task["id"])

    request = urllib.request.Request(base + f"/api/tasks/{task['id']}/events?since=0")
    kinds: list[str] = []
    with urllib.request.urlopen(request, timeout=20) as response:
        assert response.headers["Content-Type"].startswith("text/event-stream")
        for _ in range(200):
            line = response.readline().decode()
            if not line.startswith("data: "):
                if not line:
                    break
                continue
            kinds.append(json.loads(line[len("data: ") :])["kind"])
            if kinds[-1] == "done":
                break
    assert "start" in kinds
    assert "approval-request" in kinds
    assert "diff" in kinds
    assert kinds[-1] == "done"


def test_chat_stream_persists_conversation(server):
    base, app, _ = server
    app.provider = FakeProvider(["hello from the model"])

    request = urllib.request.Request(
        base + "/api/chat/stream",
        data=json.dumps({"message": "hi"}).encode(),
        method="POST",
    )
    request.add_header("Content-Type", "application/json")
    tokens: list[str] = []
    done: dict = {}
    with urllib.request.urlopen(request, timeout=20) as response:
        for _ in range(100):
            line = response.readline().decode()
            if not line.startswith("data: "):
                if not line:
                    break
                continue
            event = json.loads(line[len("data: ") :])
            if event["kind"] == "token":
                tokens.append(event["text"])
            elif event["kind"] == "done":
                done = event
                break
    assert "".join(tokens).strip() == "hello from the model"
    conversation_id = done["conversation_id"]

    history = _call(base, "GET", f"/api/chat/history?id={conversation_id}")[1]
    assert [message["role"] for message in history["messages"]] == ["user", "assistant"]
    conversations = _call(base, "GET", "/api/chat/conversations")[1]["conversations"]
    assert conversations[0]["id"] == conversation_id


def test_cross_origin_mutation_is_refused(server):
    base, _, _ = server
    status, payload = _call(
        base, "POST", "/api/tasks", {"task": "x"}, origin="http://evil.example"
    )
    assert status == 403
    assert "cross-origin" in payload["error"]

    status, _ = _call(
        base, "POST", "/api/settings", {"repairs": 1}, origin="http://127.0.0.1:5173"
    )
    assert status == 200


def test_invalid_requests_are_rejected(server):
    base, _, _ = server
    status, _ = _call(base, "POST", "/api/tasks", {"task": ""})
    assert status == 422
    status, _ = _call(base, "POST", "/api/tasks", {"task": "ok", "dry_run": "yes"})
    assert status == 422
    status, _ = _call(base, "POST", "/api/settings", {"repairs": 99})
    assert status == 422
    status, payload = _call(base, "POST", "/api/settings", {"keep_failed": True, "repairs": 1})
    assert status == 200
    assert payload["preferences"] == {"keep_failed": True, "repairs": 1}
    status, _ = _call(base, "GET", "/api/tasks/doesnotexist")
    assert status == 404


def test_unknown_task_and_approval(server):
    base, _, _ = server
    status, _ = _call(base, "GET", "/api/tasks/abcdef123456")
    assert status == 404
    status, _ = _call(base, "POST", "/api/approvals/abcdef123456", {"approve": True})
    assert status == 404


def test_non_loopback_bind_is_refused(tmp_path):
    app = WebApp(settings=_settings(tmp_path), project_root=tmp_path, provider=FakeProvider(["x"]))
    try:
        with pytest.raises(WebError):
            create_server(app, host="0.0.0.0", port=0)
    finally:
        app.close()


def test_static_bundle_fallback_is_explained(server):
    base, _, _ = server
    with urllib.request.urlopen(base + "/", timeout=10) as response:
        status = response.status
        body = response.read().decode()
    assert status == 200
    assert "DevAI" in body


def test_web_app_rejects_a_missing_project(tmp_path):
    with pytest.raises(WebError):
        WebApp(settings=_settings(tmp_path), project_root=tmp_path / "missing")


def test_file_endpoint_serves_unicode_text(server):
    base, _, project = server
    (project / "README.md").write_text(
        "# DevAI\n\nراهنمای فارسی موتور کد‌نویسی.\n", encoding="utf-8"
    )
    (project / "mixed.txt").write_text("hello دنیا — 42 ✅\n", encoding="utf-8")
    (project / "empty.txt").write_text("", encoding="utf-8")

    status, payload = _call(base, "GET", "/api/file?path=README.md")
    assert status == 200
    assert payload["content"] == "# DevAI\n\nراهنمای فارسی موتور کد‌نویسی."
    assert payload["lines"] == 3

    status, payload = _call(base, "GET", "/api/file?path=mixed.txt")
    assert status == 200 and payload["content"] == "hello دنیا — 42 ✅"

    status, payload = _call(base, "GET", "/api/file?path=empty.txt")
    assert status == 200
    assert payload["content"] == "" and payload["lines"] == 0


def test_file_endpoint_strips_utf8_bom(server):
    base, _, project = server
    (project / "bom.md").write_bytes(codecs.BOM_UTF8 + "# سلام\nدنیا\n".encode())
    status, payload = _call(base, "GET", "/api/file?path=bom.md")
    assert status == 200
    assert payload["content"] == "# سلام\nدنیا"
    assert not payload["content"].startswith("\ufeff")


def test_file_endpoint_reports_binary_and_invalid_utf8(server):
    base, _, project = server
    (project / "logo.dat").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
    (project / "broken.txt").write_bytes(b"plain \xff\xfe bytes\n")

    status, payload = _call(base, "GET", "/api/file?path=logo.dat")
    assert status == 415 and "binary" in payload["error"]

    status, payload = _call(base, "GET", "/api/file?path=broken.txt")
    assert status == 415 and "binary" in payload["error"]


def test_file_endpoint_rejects_unsafe_paths(server):
    base, _, _ = server
    assert _call(base, "GET", "/api/file?path=../../etc/passwd")[0] == 403
    assert _call(base, "GET", "/api/file?path=/etc/passwd")[0] == 404
    assert _call(base, "GET", "/api/file?path=.env")[0] == 403
    assert _call(base, "GET", "/api/file?path=bad%00name")[0] == 422


def test_file_endpoint_keeps_size_limit(server):
    base, _, project = server
    (project / "big.txt").write_text("x" * (MAX_FILE_BYTES + 50_000), encoding="utf-8")
    status, payload = _call(base, "GET", "/api/file?path=big.txt")
    assert status == 200
    assert 0 < len(payload["content"]) <= MAX_FILE_BYTES


def test_unknown_task_events_is_a_plain_404(server):
    """The stream must fail before SSE headers, not inside the body."""
    base, _, _ = server
    status, payload = _call(base, "GET", "/api/tasks/abcdef123456/events")
    assert status == 404
    assert "unknown task" in payload["error"]


def test_task_slot_is_released_after_a_run(server):
    base, app, _ = server
    _, first = _call(base, "POST", "/api/tasks", {"task": "set VALUE to 2"})
    _finish_task(base, first["id"])

    assert app._current_task == ""
    status, second = _call(
        base, "POST", "/api/tasks", {"task": "set VALUE to 2", "dry_run": True}
    )
    assert status == 202, second
    _finish_task(base, second["id"])


def test_settings_do_not_expose_secrets(server):
    base, _, _ = server
    payload = _call(base, "GET", "/api/settings")[1]
    text = json.dumps(payload).lower()
    assert "api_key" not in text
    assert "password" not in text
    assert "secret_key" not in text
    assert "ollama_host" in payload
