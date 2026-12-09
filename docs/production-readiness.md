# DevAI production readiness

Status date: 2026-12-08. Scope: the local build in this directory. Nothing is
deployed and no service is exposed.

## 1. Current status

**Ready for single-user, local use: yes.**
**Ready as a public multi-user service: no** (no authentication, and the API
deliberately refuses non-loopback origins).

Readiness estimate for the intended product (a local coding assistant on one
machine): **85%**. The remaining 15% is not deployment plumbing — it is model
quality on edit tasks (see §4) and the deliberate absence of remote access.

| Area | State |
|---|---|
| Engine (scan, RAG, tools, workflow, checkpoints) | complete, tested |
| Local web UI (React + stdlib HTTP + SSE) | complete, tested |
| Approvals (WRITE/EXEC) | enforced server-side, no auto-approve path |
| Tests | 256 passed, `ruff` clean, frontend builds |
| Installation / startup scripts | present and exercised |
| Deployment documentation | this file + `docs/deployment-guide.md` |
| Remote/multi-user access | not supported by design |

## 2. Verified results (run on 2026-12-08)

All commands were run in this checkout; the exit status was checked.

| Check | Command | Result |
|---|---|---|
| Unit/integration tests | `.venv/bin/python -m pytest` | **256 passed** in 50–125 s (wall clock depends on machine load), exit 0 |
| Lint | `.venv/bin/python -m ruff check src tests scripts` | "All checks passed!", exit 0 |
| Frontend build | `cd web && npm run build` | 40 modules, 177.28 kB JS (55.36 kB gzip), 12.55 kB CSS, exit 0 |
| Health endpoint | `curl /api/health` | `200 {"ok": true, "service": "devai-web"}` |
| Static bundle | `curl /` | `200`, React app shell |
| Ollama connection | `curl 127.0.0.1:11434/api/version` | `0.40.18` |
| Model availability | `curl /api/tags` | `qwen2.5-coder:0.5b` |
| Project scan (`/api/status`) | `curl /api/status` | project `devai`, 141 files, Python 99 / TS 13 / Markdown 12, 21 test files |
| Persian README | `/api/file?path=README.md` | `200`, 236 lines, Persian text intact, no BOM |
| Binary rejection | `/api/file?path=web/node_modules/.bin/esbuild` | `415` |
| Path traversal | `/api/file?path=../../etc/passwd` | `403` |
| NUL in path | `/api/file?path=bad%00name` | `422` |
| Unknown task stream | `/api/tasks/deadbeef0000/events` | `404` (was `200` + broken SSE body; fixed) |
| Project Explorer | browser, opened `README.md` | rendered 230 Persian lines, no error note |
| Local web server | `scripts/devai_web.sh` / `python -m devai web` | binds `127.0.0.1:8787` only |
| Healthcheck script | `scripts/healthcheck.sh` | all 8 checks OK → `RESULT healthy`, exit 0 |
| Real chat (Ollama) | `POST /api/chat/stream` "reply ok" | streamed `start`→`token`→`done`→`end`, 2 tokens, 41.75 tok/s, TTFT 15.8 s |
| Real coding task | `devai --project /tmp/devai-smoke -y code fix …` (isolated data dir) | workflow failed safely: no valid edit, tests failed, checkpoint `20261208-220654-545f` created, change rolled back, `calc.py` byte-identical afterwards |

Not verified automatically: a full coding task clicked through the browser (it
needs 60–90 s and a human approval click). The same engine path was exercised
from the CLI with the real model and `-y`, and by `tests/test_web.py` with a fake
provider. The real run above also shows the honest limit: on a trivial
`add()` bug the 0.5B model produced no usable edit, so the task failed and the
rollback kept the workspace unchanged.

## 3. What was fixed during this audit

1. **Stuck task lock (critical).** If a task could not start (service not
   ready, or the workflow constructor failed), `_current_task` stayed set and
   every later `POST /api/tasks` returned `409` until restart. The marker is now
   cleared on every exit path, and `start_task` heals a stale marker.
2. **Broken SSE error path.** An unknown task id on `/api/tasks/{id}/events`
   returned `200` and then a JSON error *inside* the event stream. The task is
   now resolved before the headers are sent, so the client gets a clean `404`.
3. **Stream lifetime.** The event stream closed after 120 s, which is shorter
   than a long approval wait (approvals alone may take up to 300 s). The cap is
   now 1800 s, and the chat page polls the task until it reaches a final state.
4. **Unbounded task memory.** Finished task states stayed in memory for the
   life of the process. The last 30 are kept; history and checkpoints remain on
   disk for rollback.
5. **Security headers.** Responses now send `X-Content-Type-Options: nosniff`,
   `Referrer-Policy: no-referrer` and `X-Frame-Options: DENY`.
6. **Docs and hygiene.** README install/start/test-count corrections,
   `.gitignore` for the extracted Ollama runtime and build output,
   `scripts/healthcheck.sh`, and this deployment documentation.

## 4. Known limitations (measured, not hidden)

- **Edit quality of the 0.5B model is low.** On the 9-task Django benchmark the
  verified pass rate is 2–3 of 9 across runs (33% best). Read-only tasks
  (`analyze`, `find_bug`) pass reliably; code-editing tasks pass 0–1 per run.
  Migration creation passes 2 of 3. These are real measurements from
  `data/reports/coding-benchmark-*.md`, not estimates.
- **Speed.** ~22.3 tok/s on this CPU; one task takes 49–88 s, a chat answer
  with retrieval can wait 10–15 s for the first token.
- **One task at a time.** A second task returns `409` while one is running.
- **`migrate` is never run.** DevAI creates and inspects migrations only. The
  user runs `manage.py migrate`.
- **GitHub integration (Phase 9) is not implemented.** Only local git is read.
- **No authentication and no TLS.** The server refuses non-loopback binds and
  refuses non-local `Origin` on mutating requests. Remote use must go through an
  SSH tunnel (see the deployment guide).
- **Approval timeout is a denial.** 300 s without an answer = rejected.
- **Single worker.** The HTTP server is threaded, but the engine uses one model
  and one task slot; it is not a queue for many users.
- **No database migrations for the app itself.** SQLite schema versioning is
  internal (`SCHEMA_VERSION`); there is no downgrade path.

## 5. Remaining blockers

| Blocker | Needed for | Severity |
|---|---|---|
| (none) | Local single-user deployment | — |
| Authentication + Origin allowlist | Public/remote URL | blocking for public use |
| TLS behind a reverse proxy | Public/remote URL | blocking for public use |
| Better model or stronger edit guidance | Reliable code edits | product limit, not a defect |
| Multi-user job queue | Shared server | out of scope |

## 6. Security posture (verified in code and tests)

- Every tool call goes through `SecurityPolicy`; `WRITE` and `EXEC` block on an
  approval, and the web layer has no endpoint that bypasses it.
- Approval timeout is denial; there is no auto-approve flag in the web app.
- Paths resolve inside the selected project only; `..` escapes → `403`,
  secret paths (`.env`, keys, `.git`) → `403`, NUL/invalid → `422`.
- Request bodies are capped at 1 MB; unknown routes → `404`; exceptions return
  `internal error: <type>` without a traceback.
- Non-loopback bind is refused by `create_server()`.
- Command execution runs without a shell through the existing tool sandbox;
  dangerous commands are blocked before approval is even requested.
- No secret is written to the frontend: `/api/settings` exposes limits only.

## 7. How to re-run this audit

```bash
# The full suite needs the bench extra: 3 Django tests fail without Django.
.venv/bin/pip install -e ".[dev,bench]"
.venv/bin/python -m pytest -q
.venv/bin/python -m ruff check src tests scripts
(cd web && npm run build)
scripts/healthcheck.sh
```
