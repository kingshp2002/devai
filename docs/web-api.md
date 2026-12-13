# DevAI Web API (local only)

The interface is served by a stdlib `ThreadingHTTPServer` in `src/devai/web/server.py`.
Every route delegates to `WebApp` (`src/devai/web/app.py`), which calls the **existing**
engine: `CodingWorkflow`, `OllamaClient`, `Retriever`, `MemoryStore`, `CodeSearchTool`,
`CheckpointManager`, `run_quality`. No engine logic is re-implemented here.

- Bind: `127.0.0.1` (or `localhost`/`::1`) only. `create_server()` raises for anything else.
- Bodies: JSON, at most 1 MB. Non-JSON or non-object bodies → `400`.
- `Cache-Control: no-store` on every response.
- Static files come from `web/dist`; unknown paths fall back to `index.html` (SPA).

## Endpoints

| Method | Path | Query / body | Returns |
|---|---|---|---|
| GET | `/api/health` | — | `{ok, service}` |
| GET | `/api/status` | — | Ollama state, model spec, RAM, project profile, agent state, `recent_tasks`, `limits` |
| GET | `/api/projects` | — | `{projects: [{path, name, current}], current}` |
| POST | `/api/project` | `{path}` | project profile after switching (absolute directory only) |
| GET | `/api/tree` | `path`, `offset`, `limit` (≤200) | `{path, entries: [{name, path, dir, size}], total, next}` |
| GET | `/api/file` | `path`, `start`, `end` | `{path, content, start, end, lines, truncated}` |
| GET | `/api/search` | `q`, `limit` (≤60) | `{matches: [{path, line, text}], count, query}` |
| GET | `/api/settings` | — | model, host, preferences, engine limits |
| POST | `/api/settings` | `{repairs?: 0..3, keep_failed?: bool}` | updated settings view |
| GET | `/api/tasks` | `limit` | `{tasks: [history], active: [running]}` |
| POST | `/api/tasks` | `{task, dry_run?}` | task state (`202`); one task at a time (`409`) |
| GET | `/api/tasks/{id}` | — | task state: status, steps, diff, checks, report. `report.verified` is true only when a check ran and passed; `report.outcome` names the result (`completed`, `verification_failed`, `no_changes`, `approval_denied`, `execution_error`, `timeout`, `dry_run`) |
| GET | `/api/tasks/{id}/events` | `since` | SSE stream of workflow events |
| POST | `/api/tasks/{id}/rollback` | `{force?}` | `{checkpoint, restored, ...}` |
| GET | `/api/checkpoints` | — | `{checkpoints}` |
| GET | `/api/approvals` | — | `{approvals: [pending]}` |
| POST | `/api/approvals/{id}` | `{approve: bool}` | `{id, approved}` |
| GET | `/api/chat/conversations` | — | `{conversations}` |
| GET | `/api/chat/history` | `id` | conversation plus messages |
| POST | `/api/chat/stream` | `{message, conversation_id?}` | SSE: `start`, `token`…, `done`, `end` |

## Approvals

`SecurityPolicy` takes a synchronous approver. The web app publishes each request as a
`PendingApproval`, emits an `approval-request` event, and the worker thread blocks on a
`threading.Event`. `POST /api/approvals/{id}` resolves it. A 300 s timeout resolves to
**denial**; nothing is auto-approved, and there is no endpoint that skips the policy.
The approval only ever covers what the policy asked for: `WRITE` (with the exact path and
content digest) or `EXEC` (with the exact command). There is no shell endpoint.

## Task events (SSE)

`data: {"kind": ..., "at": ..., "payload": {...}}` frames, one per workflow event:
`start`, `context`, `approval-request`, `approval-resolved`, `diff`, `step`, `check`,
`done`, `error`. A `ping` frame is sent every 10 s so proxies and browsers keep the
connection alive; the stream closes when the task leaves `queued`/`running`.

## Scoping and secret handling

- `WebApp` narrows `settings.workspace_roots` to the selected project on every switch, so
  every tool's own path check applies unchanged.
- Requested paths are resolved against the project root; anything outside it → `403`.
- `.env`, keys, `.git`, and other secret paths are refused by `/api/tree` and `/api/file`
  (same `is_secret_path` used by the engine) → `403`.
- `/api/file` serves UTF-8 text only and strips a leading UTF-8 BOM: Persian,
  Arabic, Cyrillic, CJK and emoji content are returned normally. The read itself is
  capped at `MAX_FILE_BYTES` (200 KB) and paged with `start`/`end`; a multi-byte
  character split by that cap is dropped instead of corrupting the text.
- Binary detection is content-based, not ASCII-based: a NUL byte, invalid UTF-8
  (including legacy single-byte encodings) or more than 5% control characters →
  `415` (`binary files are not shown`). The whole served window is checked, not just
  a prefix. Known
  binary suffixes (`.png`, `.zip`, `.so`, …) are refused before reading, also `415`.
- Paths stay inside the project root: `..` escapes → `403`, secret paths → `403`,
  absolute paths are treated as project-relative, and NUL bytes or unparsable paths
  → `422`.
- Settings expose limits read-only; secrets never appear in any response.

## Origin checks

`POST` with an `Origin` header must match `http://127.0.0.1[:port]` or
`http://localhost[:port]`, otherwise `403`. Requests without `Origin` (same-origin
`fetch`, `curl`) are allowed. `OPTIONS` is answered for the local origin only.
