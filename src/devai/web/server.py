"""Local HTTP API for the DevAI web interface (stdlib only).

The server is a thin adapter: every route delegates to :class:`WebApp`, which
delegates to the existing coding engine.  It binds to loopback, rejects
cross-origin mutations, caps request bodies and serves the built React bundle
from ``web/dist``.  There is no endpoint that runs an arbitrary shell command.
"""

from __future__ import annotations

import json
import logging
import mimetypes
import re
import sys
import traceback
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from devai.web.app import MAX_BODY_BYTES, WebApp, WebError

logger = logging.getLogger("devai.web")

WEB_DIST = Path(__file__).resolve().parents[3] / "web" / "dist"
LOCAL_ORIGIN = re.compile(r"^http://(127\.0\.0\.1|localhost)(:\d+)?$")


class DevAIHandler(BaseHTTPRequestHandler):
    server_version = "DevAI"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    @property
    def app(self) -> WebApp:
        return self.server.app  # type: ignore[attr-defined]

    # -- entry points -------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def do_OPTIONS(self) -> None:  # noqa: N802
        if not self._origin_allowed():
            self._json({"error": "cross-origin request refused"}, HTTPStatus.FORBIDDEN)
            return
        self.send_response(HTTPStatus.NO_CONTENT)
        self._cors()
        self.send_header("Allow", "GET, POST, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        logger.info("%s - %s", self.address_string(), format % args)

    # -- dispatch -----------------------------------------------------------
    def _dispatch(self, method: str) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        query = parse_qs(parsed.query)
        try:
            if path.startswith("/api/"):
                if method == "POST" and not self._origin_allowed():
                    raise WebError("cross-origin request refused", status=403)
                payload = self._read_json() if method == "POST" else {}
                self._route(method, path, query, payload)
            elif method == "GET":
                self._static(path)
            else:
                self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)
        except WebError as exc:
            self._json({"error": str(exc)}, exc.status)
        except BrokenPipeError:  # client navigated away mid-stream
            return
        except Exception as exc:  # never leak a traceback to the browser
            logger.error("request failed: %s", exc)
            logger.debug(traceback.format_exc())
            self._json({"error": f"internal error: {type(exc).__name__}"}, 500)

    def _route(
        self, method: str, path: str, query: dict[str, list[str]], body: dict[str, Any]
    ) -> None:
        app = self.app
        if method == "GET" and path == "/api/status":
            self._json(app.status())
        elif method == "GET" and path == "/api/health":
            self._json({"ok": True, "service": "devai-web"})
        elif method == "GET" and path == "/api/projects":
            self._json({"projects": app.projects(), "current": str(app.project_root)})
        elif method == "POST" and path == "/api/project":
            self._json(app.select_project(str(body.get("path", ""))))
        elif method == "GET" and path == "/api/tree":
            self._json(
                app.tree(
                    self._one(query, "path", ""),
                    offset=self._int(query, "offset", 0),
                    limit=self._int(query, "limit", 200),
                )
            )
        elif method == "GET" and path == "/api/file":
            self._json(
                app.file(
                    self._one(query, "path", ""),
                    start=self._int(query, "start", 1),
                    end=self._int(query, "end", 0),
                )
            )
        elif method == "GET" and path == "/api/search":
            self._json(
                app.search(self._one(query, "q", ""), limit=self._int(query, "limit", 30))
            )
        elif method == "GET" and path == "/api/settings":
            self._json(app.settings_view())
        elif method == "POST" and path == "/api/settings":
            self._json(app.update_settings(body))
        elif method == "GET" and path == "/api/tasks":
            self._json(app.tasks(limit=self._int(query, "limit", 50)))
        elif method == "POST" and path == "/api/tasks":
            dry_run = body.get("dry_run", False)
            if not isinstance(dry_run, bool):
                raise WebError("dry_run must be a boolean", status=422)
            self._json(app.start_task(str(body.get("task", "")), dry_run=dry_run), 202)
        elif method == "GET" and path == "/api/approvals":
            self._json({"approvals": app.approvals()})
        elif method == "GET" and path == "/api/checkpoints":
            self._json({"checkpoints": app.checkpoints()})
        elif method == "GET" and path == "/api/chat/conversations":
            self._json({"conversations": app.conversations()})
        elif method == "GET" and path == "/api/chat/history":
            self._json(app.chat_history(self._int(query, "id", 0)))
        elif method == "POST" and path == "/api/chat/stream":
            conversation_id = body.get("conversation_id")
            if conversation_id is not None and not isinstance(conversation_id, int):
                raise WebError("conversation_id must be an integer", status=422)
            _, stream = app.chat_stream(
                str(body.get("message", "")), conversation_id=conversation_id
            )
            self._sse(stream)
        else:
            match = re.fullmatch(r"/api/tasks/([0-9a-f]{6,32})", path)
            if match and method == "GET":
                self._json(app.task(match.group(1)))
                return
            match = re.fullmatch(r"/api/tasks/([0-9a-f]{6,32})/events", path)
            if match and method == "GET":
                task_id = match.group(1)
                # Resolve the task before the SSE headers are sent: the stream
                # body cannot carry an error status once it has started.
                app.task(task_id)
                self._sse(app.task_events(task_id, since=self._int(query, "since", 0)))
                return
            match = re.fullmatch(r"/api/tasks/([0-9a-f]{6,32})/rollback", path)
            if match and method == "POST":
                force = body.get("force", False)
                if not isinstance(force, bool):
                    raise WebError("force must be a boolean", status=422)
                self._json(app.rollback(match.group(1), force=force))
                return
            match = re.fullmatch(r"/api/approvals/([0-9a-f]{6,32})", path)
            if match and method == "POST":
                self._json(app.decide(match.group(1), body.get("approve") is True))
                return
            raise WebError("not found", status=404)

    # -- request helpers ----------------------------------------------------
    def _read_json(self) -> dict[str, Any]:
        raw_length = self.headers.get("Content-Length", "0")
        try:
            length = int(raw_length)
        except ValueError as exc:
            raise WebError("invalid Content-Length", status=400) from exc
        if length > MAX_BODY_BYTES:
            raise WebError("request body too large", status=413)
        data = self.rfile.read(length) if length else b""
        if not data:
            return {}
        try:
            parsed = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise WebError("request body must be JSON", status=400) from exc
        if not isinstance(parsed, dict):
            raise WebError("request body must be a JSON object", status=400)
        return parsed

    def _origin_allowed(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True  # same-origin fetch and curl send no Origin
        return bool(LOCAL_ORIGIN.match(origin))

    def _one(self, query: dict[str, list[str]], key: str, default: str) -> str:
        values = query.get(key)
        return values[0] if values else default

    def _int(self, query: dict[str, list[str]], key: str, default: int) -> int:
        raw = self._one(query, key, "")
        if not raw:
            return default
        try:
            return int(raw)
        except ValueError as exc:
            raise WebError(f"{key} must be an integer", status=422) from exc

    def _security_headers(self) -> None:
        """Cheap hardening for a local, single-user server."""
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")

    def _cors(self) -> None:
        origin = self.headers.get("Origin")
        if origin and LOCAL_ORIGIN.match(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")

    def _json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(int(status))
        self._cors()
        self._security_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _sse(self, events: Any) -> None:
        self.send_response(HTTPStatus.OK)
        self._cors()
        self._security_headers()
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        try:
            for event in events:
                chunk = f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode()
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            return
        finally:
            try:
                self.close_connection = True
            except Exception:  # pragma: no cover
                pass

    # -- static bundle ------------------------------------------------------
    def _static(self, path: str) -> None:
        if not WEB_DIST.is_dir():
            self._html_fallback()
            return
        relative = path.lstrip("/") or "index.html"
        candidate = (WEB_DIST / relative).resolve()
        if candidate != WEB_DIST and WEB_DIST not in candidate.parents:
            self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)
            return
        if candidate.is_dir():
            candidate = candidate / "index.html"
        if not candidate.is_file():
            candidate = WEB_DIST / "index.html"
        if not candidate.is_file():  # pragma: no cover
            self._html_fallback()
            return
        body = candidate.read_bytes()
        content_type = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
        self.send_response(HTTPStatus.OK)
        self._security_headers()
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _html_fallback(self) -> None:
        body = (
            b"<!doctype html><meta charset='utf-8'><title>DevAI</title>"
            b"<style>body{background:#0a0a0b;color:#d7d7db;font:15px system-ui;"
            b"padding:48px;line-height:1.6}code{color:#d4af37}</style>"
            b"<h1>DevAI interface is not built</h1>"
            b"<p>Build the frontend once, then reload this page:</p>"
            b"<pre><code>cd web &amp;&amp; npm install &amp;&amp; npm run build</code></pre>"
            b"<p>Or run <code>scripts/devai_web.sh</code>, which builds automatically.</p>"
        )
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class DevAIServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], app: WebApp) -> None:
        super().__init__(address, DevAIHandler)
        self.app = app
        self.url = f"http://{address[0]}:{self.server_address[1]}"


def create_server(app: WebApp, *, host: str = "127.0.0.1", port: int = 8787) -> DevAIServer:
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise WebError(
            f"refusing to bind {host!r}: the DevAI interface is local-only", status=403
        )
    return DevAIServer((host, port), app)


def serve(app: WebApp, *, host: str = "127.0.0.1", port: int = 8787) -> None:
    server = create_server(app, host=host, port=port)
    print(f"DevAI web interface: {server.url}")
    print("Local only. Press Ctrl+C to stop.")
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        server.server_close()
        app.close()


def main(argv: list[str] | None = None) -> int:
    from devai.cli.main import main as cli_main

    return cli_main(["web", *(argv or sys.argv[1:])])


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
