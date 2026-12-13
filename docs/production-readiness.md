# DevAI production readiness

Status date: 2026-12-13. Scope: the local build in this directory. Nothing is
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
| Tests | 337 passed, `ruff` clean, frontend builds |
| Installation / startup scripts | present and exercised |
| Deployment documentation | this file + `docs/deployment-guide.md` |
| Remote/multi-user access | not supported by design |

## 2. Verified results (run on 2026-12-08)

All commands were run in this checkout; the exit status was checked.

| Check | Command | Result |
|---|---|---|
| Unit/integration tests | `.venv/bin/python -m pytest` | **337 passed** in ~120–260 s (wall clock depends on machine load), exit 0 |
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

Audit round of 2026-12-13 (security, reliability and index correctness):

7. **Two interpreters could disagree on a command (critical).** Validation used
   regular expressions on the raw string while execution used a shell, so a
   newline or a quoted operator could mean two different things. A quote-aware
   scanner plus `shlex.split` now produce one argv list, and exactly that list
   runs with `shell=False`. Redirection, pipes, `;`, `&&`, backticks, `$(...)`,
   `${...}`, multi-line input, absolute executable paths and `FOO=1 cmd` are
   refused before approval.
8. **Executable-path masquerade (high).** `/tmp/evil/ls -la` was classified as
   the read-only `ls`. A command name must now be a bare name; a path or `~` is
   blocked, and an argument that names a secret file is blocked.
9. **Prompt injection through project text (high).** README files, retrieved
   code and memory notes were inserted as plain text. They are now wrapped in
   `<<<UNTRUSTED-PROJECT-DATA>>>` blocks, the system prompt states the rule, and
   injection-like lines are detected and named in the audit record. Approval
   stays in Python, so no text can grant it.
10. **"done" without verification (high).** A quality report whose checks were
   all skipped counted as ok, so the workflow reported success without running
   anything. `QualityReport.verified` now requires a real pass and no failure;
   every exit path sets an explicit `outcome`, and the loop reports
   `partially_completed` when a step failed.
11. **Non-atomic writes (medium).** File writes and rollback now use a temporary
   file, `fsync` and `os.replace`, so a crash cannot leave a half-written file.
12. **Unbounded model stream (medium).** `timeout=None` could wait forever;
   there is now a read-idle timeout and a total deadline. A retry no longer
   re-sends a request whose tokens were already streamed, which used to
   duplicate output. On Ollama < 0.5 the JSON-schema format is downgraded to
   `json` with a warning instead of failing silently.
13. **Python snippet leftovers (medium).** `python_exec` now deletes its snippet
   on success, failure and timeout, and kills the whole process group on
   timeout.
14. **Index correctness (medium).** Documents were unique by `path` alone, so a
   second project overwrote the first project's rows. The schema (version 2)
   now keys documents by `(root, path)` with an in-place migration. A file that
   becomes unreadable loses its stale chunks, and overlapping windows in large
   files actually overlap (the tail was computed after the buffer was cleared).

## 4. Known limitations (measured, not hidden)

- **Edit quality of the 0.5B model is low.** Two rounds before the audit
  passed 3 of 18 runs (17%); two rounds after passed 2 of 18 (11%). The
  difference is inside run-to-run noise, so the audit claims no quality gain.
  Only read-only tasks (`analyze`, `find_bug`) passed in any round; every
  code-editing task failed in both rounds. Real measurements from the four
  runs, not estimates.
- **Speed.** 25.2 tok/s generation on this CPU; one benchmark task took 54–85 s,
  a chat answer with retrieval can wait 10–15 s for the first token.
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
- Command execution runs without a shell: one parsed argv list, classified and
  run as the same list. Dangerous commands are blocked before approval is
  requested.
- Project text cannot act as an instruction: it is wrapped in data markers, the
  system prompt says so, and permissions are decided in Python only.
- A run says `done` only when a check really ran and passed; status, outcome and
  the per-check results are separate fields.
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

## 8. Release 0.1.0 — frozen on 2026-12-14

This section lists only what was executed and observed. The archive is
`release/devai-0.1.0.tar.gz`; its SHA256 is published next to it as
`release/devai-0.1.0.tar.gz.sha256` (a hash cannot live inside the file it
describes).

### 8.1 Archive contents (verified by extracting it)

| Check | Result |
|---|---|
| Entries | 202 |
| Source, tests, scripts, docs, web source + `web/dist` | present |
| New modules `security/untrusted.py`, `utils/atomic_io.py` | present |
| New test files (shell, injection, outcomes, release security) | present |
| `src/devai/db/schema.sql` (version 2) | present |
| `.venv`, `web/node_modules`, `data/`, `*.db`, `*.gguf`, `.env`, model tarballs | absent |
| `scripts/*.sh` executable bit | preserved (`-rwxrwxr-x`) |

### 8.2 Clean installation (new directory, Python 3.12.3)

| Step | Command | Result |
|---|---|---|
| Environment | `python3.12 -m venv .venv` | exit 0 |
| Dependencies | `.venv/bin/pip install -e ".[dev,bench]"` | exit 0, 22 packages |
| CLI startup | `.venv/bin/devai --help` | exit 0, all 12 subcommands listed |
| Configuration | `cp .env.example .env` | loaded by `devai doctor` |
| Database | `devai doctor` | `schema v2/2`, created on first run |
| Frontend build | `npm ci && npm run build` | exit 0, 177.28 kB JS (55.36 kB gzip), 12.55 kB CSS |
| Web startup | `python -m devai web` | listens on `127.0.0.1` only |
| Health endpoint | `GET /api/health` | `200 {"ok": true, "service": "devai-web"}` |
| Static app | `GET /` | `200` |
| Persian README | `GET /api/file?path=README.fa.md` | `200`, 250 lines, Persian text, no BOM |
| Healthcheck | `scripts/healthcheck.sh` | 8 checks OK, `RESULT healthy`, exit 0 |

### 8.3 Classification for this release

**Verified.** Shell argv execution without a shell; approval gate for WRITE and
EXEC; path and symlink containment; secret-file refusal; atomic writes;
checkpoint and rollback; honest `verified`/`outcome` reporting; snippet cleanup
and process-group kill on timeout; Ollama idle timeout and no retry after
tokens; prompt-injection wrapping for README, memory and retrieved chunks;
`(root, path)` index isolation with the v1→v2 migration; 337 passing tests;
clean archive install.

**Experimental.** Code-editing success with `qwen2.5-coder:0.5b` (2 of 18 runs
after hardening). Django migration generation. Targeted test selection. The
JSON-schema `format` path depends on Ollama ≥ 0.5 (falls back to `json`).

**Known limitations.** One coding task at a time; loopback only; no
authentication or TLS; `migrate` is never run; GitHub read integration absent;
single model.

**Security limitations (residual risk).** Prompt-injection detection is
pattern-based and can be evaded; it is *not* a security boundary. The real
boundary is the Python-side policy, which no model text can change. A command
the user approves is executed with the user's permissions and no OS sandbox.
The web approval has no per-user identity; anyone who can reach the loopback
port can answer it. Rollback restores files DevAI wrote and refuses files the
user changed afterwards.

**Model limitations.** 0.5B edit quality is the main gap. Read-only questions
pass sometimes; code edits passed in none of the four measured rounds.
