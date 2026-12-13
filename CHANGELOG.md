# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Release

- Release 0.1.0 archive rebuilt from the hardened tree: 337 tests, schema v2,
  one plain-argv shell path, honest run outcomes. Verified by a clean install
  in an empty directory (Python 3.12, fresh venv, fresh database, frontend
  build, web server, healthcheck). See `docs/production-readiness.md` §8.

### Security

- Commands are parsed once into an argv list and that same list runs with
  `shell=False`; redirection, pipes, `;`, `&&`, backticks, `$(...)`, `${...}`,
  multi-line input, absolute executable paths and `FOO=1 cmd` are refused.
- Project text (README, retrieved code, memory) is wrapped in
  `UNTRUSTED-PROJECT-DATA` blocks and the system prompt says it is data;
  injection-like lines are detected and named in the audit log.
- File writes use an atomic replace; `python_exec` removes its snippet and
  kills the process group on timeout.

### Fixed

- A `done` status is no longer possible without verification: `verified` needs a
  real passing check, and every run reports an explicit `outcome`.
- The model stream has an idle timeout and a total deadline, and a retry never
  re-sends a request that already emitted tokens.
- Documents are keyed by `(root, path)` (schema version 2, migrated in place),
  stale chunks are removed, and large-file windows really overlap.

### Added

- English `README.md` for an international audience; the Persian guide is now
  `README.fa.md`.
- `LICENSE` (MIT), `CONTRIBUTING.md`, `SECURITY.md`, `CHANGELOG.md`.
- GitHub Actions workflow: tests, lint and frontend build.
- Project logo, architecture diagrams and real UI screenshots in `docs/assets/`.
- Developer resume in `docs/career/` (Markdown, PDF, Persian).

## [0.1.0] — 2026-12-09

First complete local release. Single user, CPU only, loopback only.

### Added

- **Local engine.** Ollama client with a provider contract, model catalog,
  retries for transport errors, and a hashed fallback embedder that needs no
  download.
- **Project intelligence.** Git-ignore aware scanner, language and framework
  detection, import graph, Django static profile (settings, apps, models,
  views, URLs, middleware, database, migrations).
- **RAG.** Code-aware chunker, incremental SQLite index, retrieval with
  `path:line-line` citations, token-budgeted context builder.
- **Agent.** JSON one-action protocol, step and write budgets, structured
  output with a Pydantic contract and JSON-schema grammar constraint.
- **Coding workflow.** understand → retrieve → dependencies → plan → propose →
  diff → approve → checkpoint → apply → verify → repair → report.
- **Editing.** Line-numbered `replace_lines`, merge of several edits to one
  file, full target file with line numbers, import validation before writing,
  retry when the model hits the token cap.
- **Quality gate.** Syntax, Ruff, import check, optional type check, Django
  check, pytest.
- **Safety.** `READ`/`WRITE`/`EXEC`/`DANGEROUS` policy, approval prompts,
  audit log, file snapshots, git-based checkpoints and safe rollback.
- **Memory.** Conversations, project facts and technical knowledge in SQLite.
- **CLI.** `doctor`, `models`, `chat`, `project`, `code`, `test`, `status`,
  `checkpoint`, `django`, `quality`, `memory`, `tools`, `web`.
- **Web UI.** React + TypeScript (Vite) dashboard, streaming chat, project
  explorer, diff and approval view, task history, settings. Local API with SSE.
- **Tests.** 256 pytest tests; Ruff clean; frontend production build.
- **Docs.** Architecture, roadmap, model selection and evaluation, Django
  intelligence, reliable editing, git workflow, web API, production readiness,
  deployment guide.
- **Scripts.** `setup_ollama.sh`, `ollama_serve.sh`, `devai_web.sh`,
  `healthcheck.sh`, model and coding benchmarks.

### Fixed

- UTF-8 detection: Persian and other non-ASCII UTF-8 files open in the project
  explorer instead of being reported as binary.
- A failed task no longer keeps the task slot locked until restart.
- An unknown task id on the event stream returns a clean `404`.
- The event stream timeout matches long approval waits (1800 s), and the chat
  view polls the task after the stream ends.
- In-memory task state is pruned, so a long session does not grow without bound.
