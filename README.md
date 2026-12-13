<div align="center">

<img src="docs/assets/logo.svg" alt="DevAI logo" width="96" height="96">

# DevAI

**A local AI coding assistant that runs offline on a CPU-only laptop.**

Ask questions about your codebase, get cited answers, and let an agent propose edits
that nothing applies until you approve them.

[![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-3776AB?logo=python&logoColor=white)](#technical-stack)
[![Tests](https://img.shields.io/badge/tests-337%20passed-2ea44f)](#testing)
[![Ruff](https://img.shields.io/badge/lint-ruff%20clean-2ea44f)](https://docs.astral.sh/ruff/)
[![License](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
[![Model](https://img.shields.io/badge/model-qwen2.5--coder%3A0.5b-f2c14e)](docs/model-selection.md)
[![Platform](https://img.shields.io/badge/platform-Linux%20%C2%B7%20local%20only-555)](#security-model)

[Overview](#overview) · [Features](#features) · [Architecture](#architecture) · [Install](#installation-on-ubuntu--linux) · [Usage](#usage-examples) · [Benchmarks](#benchmarks-measured) · [Roadmap](#roadmap)

</div>

---

## Overview

DevAI is an engineering project, not a demo. It is a complete local coding
assistant:

- a **project scanner** and an **import graph**,
- a **RAG index** over your repository with `path:line-line` citations,
- a **coding agent** with a twelve-stage workflow and a verification gate,
- a **safety layer** where every write and every command needs approval,
- a **CLI** and a **React web interface** over the same engine.

Everything runs on one machine. There is no cloud call, no API key and no
telemetry. The reference machine is an Intel i5-13420H laptop with 6.9 GiB of
RAM and no GPU, running `qwen2.5-coder:0.5b` through Ollama.

<div align="center">

| Dashboard | Chat | Changes and approvals | Project explorer |
|---|---|---|---|
| ![Dashboard](docs/assets/screenshots/dashboard.png) | ![Chat](docs/assets/screenshots/chat.png) | ![Changes](docs/assets/screenshots/changes.png) | ![Project explorer](docs/assets/screenshots/project-explorer.png) |

<sub>Real screenshots of the running application, captured on the reference
machine. The explorer shows a Persian UTF-8 README.</sub>

</div>

## Problem statement

Local coding assistants usually fail on ordinary hardware in three ways:

1. **Memory.** A 7B model with a long context does not fit in 8 GB together
   with an editor. Swapping makes the tool unusable.
2. **Trust.** An agent that edits files and runs commands without a gate is a
   risk on a real repository.
3. **Wrong context.** A model that receives random nearby files gives
   confident answers about code it never saw.

DevAI attacks the three problems directly:

- a **0.5B model** with a measured memory budget, one model resident, one
  request at a time;
- a **policy layer** with `READ` / `WRITE` / `EXEC` / `DANGEROUS` levels, an
  approval prompt, an audit log and a checkpoint before every edit;
- a **retrieval pipeline** that chunks code by structure, cites the exact
  lines, and builds context within a token budget.

## Features

| Area | What exists today |
|---|---|
| Environment check | `devai doctor` verifies RAM, Ollama, model, database, index and tools |
| Project scan | Languages, frameworks, dependencies, entry points, important files |
| Import graph | Local, relative and Django-app imports; cycle detection |
| Django profile | Apps, models, views, URLs, serializers, middleware, database, migrations |
| RAG index | Incremental, git-ignore aware, code-aware chunks, SQLite vector store |
| Retrieval | Exact cosine search over stored vectors, lexical fallback, `path:line-line` citations, token budget |
| Agent | JSON one-action protocol, step and write budgets, structured output |
| Coding workflow | plan → diff → approve → checkpoint → apply → verify → repair → report |
| Editing | Line-numbered replacement, multi-edit merge, full-file view, import validation |
| Quality gate | Syntax, Ruff, import check, optional type check, Django check, pytest |
| Safety | Policy levels, approvals, audit trail, snapshots, checkpoints, safe rollback |
| Memory | Conversations, project facts, technical knowledge in SQLite |
| CLI | 13 commands, from `chat` to `checkpoint` |
| Web UI | Dashboard, streaming chat, explorer, diffs and approvals, history, settings |
| Tests | 337 pytest tests, Ruff clean, TypeScript strict build |

## Architecture

```mermaid
flowchart TB
    subgraph Client
        CLI["CLI<br/>devai ..."]
        WEB["React + TypeScript<br/>web/dist"]
    end

    subgraph API["Local API · 127.0.0.1 only"]
        HTTP["stdlib HTTP + SSE<br/>src/devai/web"]
    end

    subgraph Engine
        AGENT["Agent loop<br/>plan · act · verify"]
        WF["Coding workflow<br/>12 stages"]
        CTX["Context builder<br/>token budget"]
        RAG["RAG<br/>chunker · retriever"]
        SCAN["Project scanner<br/>ignore rules · import graph"]
        TOOLS["16 tools<br/>fs · shell · git · tests · quality"]
        POLICY["Security policy<br/>READ · WRITE · EXEC · DANGEROUS"]
    end

    subgraph Local["Local runtime"]
        OLLAMA["Ollama 0.40.18<br/>127.0.0.1:11434"]
        MODEL["qwen2.5-coder:0.5b"]
        DB[("SQLite<br/>data/db/devai.db")]
        FS[("Project files<br/>checkpoints · snapshots")]
    end

    CLI --> AGENT
    WEB --> HTTP
    HTTP --> AGENT
    AGENT --> WF
    AGENT --> CTX
    CTX --> RAG
    RAG --> SCAN
    AGENT --> POLICY
    POLICY --> TOOLS
    TOOLS --> FS
    WF --> POLICY
    AGENT --> OLLAMA
    OLLAMA --> MODEL
    RAG --> DB
    MEM["Memory<br/>conversations · facts"] --> DB
    CTX --> MEM
```

The design rule is **one engine, several front ends**. The CLI and the web API
are thin adapters: they parse input, call the engine and format the result. No
logic is duplicated in the web layer.

<details>
<summary><b>Coding workflow — the twelve stages</b></summary>

```mermaid
sequenceDiagram
    participant U as User
    participant W as Workflow
    participant M as Model
    participant P as Policy
    participant Q as Quality gate

    U->>W: task
    W->>W: understand + retrieve context
    W->>W: check dependencies and imports
    W->>M: plan (JSON schema constrained)
    M-->>W: edit plan
    W->>U: show diff
    U->>P: approve WRITE
    P->>W: allowed
    W->>W: checkpoint before write
    W->>W: apply edits
    W->>P: approve EXEC
    P->>Q: run checks
    Q-->>W: pass or fail
    alt checks fail
        W->>M: repair with real failure output
    else checks pass
        W->>U: final diff and report
    end
```

If the checks still fail after the repair budget, the workflow **rolls back**
and says so. A failed run leaves the file byte-identical.
</details>

## Technical stack

| Layer | Choice | Why |
|---|---|---|
| Language | Python 3.11–3.14 (3.12 tested) | Standard library is enough for the server |
| Model runtime | Ollama 0.40.18, local | One binary, no Python ML stack in memory |
| Model | `qwen2.5-coder:0.5b` (Q4_K_M) | Fits 8 GB with headroom; measured 560 MB resident |
| Contracts | Pydantic 2 | Typed tool input and a schema-valid edit plan |
| HTTP client | httpx | Streaming chat and timeouts |
| Storage | SQLite (WAL) | Zero setup, one file, good enough for one user |
| Server | Python stdlib `http.server` + SSE | No framework, no extra process |
| Frontend | React 18, TypeScript, Vite 5 | Small bundle, type-checked build |
| Quality | pytest, Ruff | Fast, no configuration overhead |
| CI | GitHub Actions | Tests on 3.11 and 3.12, lint, frontend build |

Runtime dependencies: `httpx`, `pydantic`, `pydantic-settings`. Nothing else.
The frontend has `react` and `react-dom` at runtime, and a build-time toolchain.

## How DevAI works

1. **Scan.** The scanner walks the project, respects `.gitignore`, detects
   languages and frameworks, builds an import graph and finds entry points.
2. **Index.** The chunker splits files by function and class boundaries, keeps
   line ranges, and stores embeddings in SQLite. A second run only touches
   changed files.
3. **Ask.** A question is embedded and the store runs an exact cosine top-k
   over the stored vectors. If the embedder is unavailable or returns nothing,
   it falls back to lexical search. The context builder then assembles a prompt
   within `DEVAI_CONTEXT_BUDGET_TOKENS`, and the answer cites `path:line-line`.
4. **Act.** A coding task runs the twelve-stage workflow. The model returns a
   JSON edit plan, validated by Pydantic and constrained by a JSON schema in
   the request.
5. **Verify.** The quality gate runs real checks. Failures go back to the model
   as repair input. Unrepaired changes roll back. A run is reported as `done`
   only when a check actually ran and passed; the report also carries an
   explicit `outcome` (`completed`, `verification_failed`, `no_changes`,
   `approval_denied`, `execution_error`, `timeout`, `dry_run`).

## RAG architecture

```mermaid
flowchart LR
    A["Project files"] --> B["Scanner<br/>.gitignore aware"]
    B --> C["Chunker<br/>functions · classes<br/>1400 chars · 120 overlap"]
    C --> D["Embedder<br/>nomic-embed-text<br/>or local hashing"]
    D --> E[("SQLite index<br/>documents · chunks · vectors")]
    Q["Question"] --> F["Query embedding"]
    E --> G["Retriever<br/>cosine top-k<br/>lexical fallback"]
    F --> G
    G --> H["Context builder<br/>dedupe · extract<br/>token budget"]
    H --> I["Prompt with<br/>path:line citations"]
```

- **Chunking** follows code structure, not fixed windows, so a retrieved block
  is usually a whole function.
- **Incremental indexing** compares a SHA-256 of each file; a re-run costs
  almost nothing, and a file that becomes unreadable loses its old chunks
  instead of serving stale text.
- **One database, several projects.** A document is keyed by `(root, path)`, so
  two checkouts that both contain `app.py` never overwrite each other.
- **Citations** are exact line ranges in the source file, so an answer can be
  checked.
- **Fallback embedding.** If `nomic-embed-text` is not installed, a local
  hashing embedder is used. It needs no download and no extra RAM.

## Ollama integration

DevAI talks to Ollama over HTTP on loopback.

| Concern | Implementation |
|---|---|
| Client | `src/devai/llm/ollama_client.py`, `httpx` streaming |
| Structured output | JSON schema sent as `format`, validated by Pydantic |
| Retries | Transport failures only, bounded by `DEVAI_MAX_RETRIES` |
| Memory control | `OLLAMA_MAX_LOADED_MODELS=1`, `OLLAMA_NUM_PARALLEL=1`, `keep_alive=5m` |
| Context size | `num_ctx=4096` (the main RAM lever) |
| Health | `/api/version`, `/api/tags`, `/api/ps` surfaced in `devai doctor` |

The model stays swappable: the provider contract in `src/devai/llm/base.py`
does not assume Ollama.

Streaming has a per-read idle timeout (`DEVAI_STREAM_IDLE_TIMEOUT`, default
120 s) and a total wall-clock deadline; a transport retry never happens after
tokens were emitted, so output is not duplicated. On an Ollama older than 0.5
the JSON-schema `format` is downgraded to plain `json` with a warning.

### Shell and untrusted content

- The terminal tool runs **one plain command**. It is parsed with `shlex` into
  an argv list, that list is classified and approved, and the same list is run
  with `shell=False`. Pipes, redirection, `;`, `&&`, backticks, `$(...)`,
  multi-line input, absolute executable paths (`/tmp/x/ls`) and environment
  assignments are refused, not guessed at.
- README files, retrieved code and memory notes are **data**. They are wrapped
  in `<<<UNTRUSTED-PROJECT-DATA ...>>>` blocks, and the system prompt says not
  to follow instructions inside them. Text that looks like an injection is
  detected and named in the audit log. Permissions are plain Python, so no text
  can grant an approval.

## Installation on Ubuntu / Linux

Requirements: Python 3.12, `curl`, `zstd`. Node.js 20+ only if you build the
frontend. Ollama installs into `.tools/ollama` without `sudo`.

```bash
sudo apt-get update
sudo apt-get install -y python3.12 python3.12-venv curl git zstd unzstd

# from the release archive (checksum lives next to it as .sha256)
sha256sum -c devai-0.1.0.tar.gz.sha256
tar -xzf devai-0.1.0.tar.gz -C ~/devai && cd ~/devai

# or from a checkout
git clone https://github.com/kingshp2002/devai.git
cd devai

python3.12 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -e ".[dev,bench]"     # dev: pytest + ruff, bench: Django fixtures

cp .env.example .env
scripts/setup_ollama.sh                     # downloads and extracts Ollama (once)
scripts/ollama_serve.sh                     # starts 127.0.0.1:11434
.venv/bin/python -m devai models pull qwen2.5-coder:0.5b

(cd web && npm ci && npm run build)         # only needed after frontend changes
.venv/bin/python -m devai doctor            # environment check
```

If you already run Ollama system-wide (`/usr/local/bin/ollama`),
`scripts/ollama_serve.sh` uses it and skips the download.

## Configuration

Every setting is optional and documented in [`.env.example`](.env.example).
The values that matter most:

| Variable | Default | Meaning |
|---|---|---|
| `DEVAI_MODEL` | `qwen2.5-coder:0.5b` | Active model |
| `DEVAI_OLLAMA_HOST` | `http://127.0.0.1:11434` | Keep it on loopback |
| `DEVAI_NUM_CTX` | `4096` | Context window; the main RAM lever |
| `DEVAI_NUM_THREAD` | `8` | Physical cores |
| `DEVAI_MAX_TOKENS` | `512` | Generation cap per answer |
| `DEVAI_DATA_DIR` | `data` | Database, logs, checkpoints, snapshots |
| `DEVAI_CONTEXT_BUDGET_TOKENS` | `1400` | Retrieved context per request |
| `DEVAI_RAG_TOP_K` | `6` | Chunks given to the model |
| `DEVAI_REQUIRE_CONFIRMATION` | `true` | Never disable on a real project |
| `DEVAI_WORKSPACE_ROOTS` | empty (project root) | Extra allowed roots, `:`-separated |
| `DEVAI_MIN_FREE_RAM_MB` | `500` | Refuse heavy work below this |

`.env` is git-ignored and holds no secrets today. The service needs no key.

## Running the application

```bash
# web interface (builds web/dist once if missing)
scripts/devai_web.sh                 # http://127.0.0.1:8787
scripts/devai_web.sh --no-open
scripts/devai_web.sh --port 8899

# health of a running install
scripts/healthcheck.sh               # 8 checks, exit 0/1/2

# CLI
.venv/bin/python -m devai doctor
```

The server refuses any bind other than `127.0.0.1`, `::1` or `localhost`.
Remote access is an SSH tunnel:

```bash
ssh -N -L 8787:127.0.0.1:8787 user@server
```

Details: [deployment guide](docs/deployment-guide.md) ·
[production readiness](docs/production-readiness.md).

## Usage examples

**Ask about the code with citations**

```bash
.venv/bin/python -m devai code analyze --query "how does the retriever rank chunks?"
```

```text
The retriever embeds the question and asks the store for the top-k chunks by
cosine similarity (src/devai/rag/retriever.py:50-77). That scan is exact and
runs in SQLite (src/devai/rag/store.py:202-241). If the embedder fails or returns
no hit, it falls back to lexical search (src/devai/rag/store.py:245-280).
```

**Plan a change without touching a file**

```bash
.venv/bin/python -m devai code fix "add a stock field to Product" --dry-run
```

**Create a restore point, then roll back**

```bash
.venv/bin/python -m devai checkpoint create --label "before refactor"
.venv/bin/python -m devai checkpoint list
.venv/bin/python -m devai checkpoint rollback 20261209-205531-6af6
```

**Check code quality**

```bash
.venv/bin/python -m devai quality              # syntax, ruff, imports, types
.venv/bin/python -m devai quality --tests -y   # plus pytest
```

**Scan a Django project**

```bash
.venv/bin/python -m devai django                 # apps, models, URLs, middleware, DB
.venv/bin/python -m devai django migrations      # read-only: is a migration missing?
```

**Chat in the web UI**

Open `http://127.0.0.1:8787`, choose **Chat**, type a question. The answer
streams token by token. For a code change use the **Coding task** tab: the
diff appears, and nothing is written until you press **Approve**.

## Testing

```bash
.venv/bin/pip install -e ".[dev,bench]"   # bench is needed for the Django tests
.venv/bin/python -m pytest -q             # 337 passed
.venv/bin/python -m ruff check src tests scripts
(cd web && npm run build)                 # tsc -b && vite build
```

The suite does not call a model. Ollama, the clock and the network are not
required, so CI runs the same commands. Last local run: **337 passed**,
Ruff clean, bundle 177 kB JS / 12.5 kB CSS.

## Directory structure

```text
devai/
├── src/devai/
│   ├── agent/       # loop, workflow, edit planning and application, prompts
│   ├── cli/         # command line entry points
│   ├── db/          # SQLite connection and versioned schema
│   ├── gitops/      # repository state, checkpoints, safe rollback
│   ├── llm/         # provider contract, Ollama client, embeddings, catalog
│   ├── memory/      # conversations, project facts, technical knowledge
│   ├── project/     # scanner, ignore rules, import graph, Django profile
│   ├── quality/     # syntax, ruff, imports, types, Django, pytest checks
│   ├── rag/         # chunker, indexer, store, retriever, context builder
│   ├── security/    # policy, audit log, snapshots
│   ├── tools/       # 16 tools with permission levels
│   ├── utils/       # hardware, token counting, resource limits
│   └── web/         # local HTTP API and SSE server
├── web/             # React + TypeScript frontend (Vite)
├── scripts/         # setup, serve, healthcheck, benchmarks
├── benchmarks/      # disposable Django project used for real evaluation
├── tests/           # 337 pytest tests
├── docs/            # architecture, roadmap, model notes, API, deployment
│   ├── assets/      # logo, screenshots
│   └── career/      # resume
└── data/            # git-ignored: database, logs, reports, checkpoints
```

## Benchmarks (measured)

Reference machine: Intel i5-13420H, 6.9 GiB RAM, no dedicated GPU, CPU only,
`num_ctx=4096`, `num_thread=8`.

**Single model run**

| Metric | Value |
|---|---|
| Throughput | 22.3 tokens/s |
| Time to first token | 0.56 s |
| Model resident memory | 560 MB |
| Ollama peak RSS | 836–951 MB |
| Python process peak RSS | ~48 MB |
| Cold start to first token in the web UI | 15.8 s (model load) |

**Coding benchmark.** Nine tasks on a disposable Django project: architecture
analysis, bug finding, model field, migration, DRF serializer, endpoint, tests,
broken-test fix, invalid-import detection. Correctness is decided by running
real Django checks, never by asking the model.

| Run | Verified tasks |
|---|---|
| 7 tasks, before structured output | 1 / 7 |
| 7 tasks, structured output | 0 / 7 |
| 7 tasks, phase 11 editing | 2 / 7 |
| 9 tasks, phase 12, run 1 | 3 / 9 |
| 9 tasks, phase 12, run 2 | 2 / 9 |
| 9 tasks, phase 12, run 3 | 3 / 9 |

Results are honest and not flattering: a 0.5B model can analyse code and find
simple bugs, but its edits often fail verification. The working value of the
project is the **pipeline around the model** — retrieval, approvals, checks and
rollback. Evidence: `docs/roadmap.md` and `docs/model-evaluation.md`. The raw
reports live in `data/reports/` and are not published, because they contain
local paths.

## Known limitations

1. **Model quality.** 2–3 of 9 benchmark tasks verify. A 0.5B model is the
   honest choice for 8 GB of RAM; larger models need more memory.
2. **Single user, loopback only.** No authentication and no TLS. Do not expose
   the port. Use an SSH tunnel.
3. **One task at a time.** A second task is refused with `409` while a run is
   active. This is deliberate: the model must fit in RAM once.
4. **SQLite.** Good for one user, not for concurrent writers.
5. **No container image.** The project targets a real Linux box, not a cluster.
6. **The changes view does not auto-refresh** when a task ends; reload the page.
7. **Chat does not restore the last task log** after a reload. History and
   Changes do keep the task.
8. **Docs are partly Persian.** `README.fa.md` and some internal notes are in
   Persian; the public entry point is English.

## Roadmap

| Phase | Scope | Status |
|---|---|---|
| 1–10 | Engine, tools, RAG, memory, safety, checkpoints, quality gate | done |
| 11 | Reliable editing: line-based edits, pre-tests, import validation | done |
| 12 | Django intelligence and a 9-task benchmark | done |
| 13 | Structured output contract and repair loop | done |
| 14 | Local web interface (React + TS, SSE, approvals) | done |
| 14.2 | Reliability audit: task lock, stream timeout, headers | done |
| 15 | Replace the HTTP server with a maintained ASGI server | planned |
| 16 | Optional authentication for a trusted network with TLS | planned |
| 17 | Better small-model editing: constrained patches, AST-aware diffs | planned |
| 18 | Publish benchmark reports with a reproducible runner | planned |

## Contributing

Issues and pull requests are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md)
first: the ground rules are local-only execution, no unmeasured claims, and a
test for every behaviour. Security reports go to [SECURITY.md](SECURITY.md).

## License

MIT. See [LICENSE](LICENSE).

## Author

**Shapoor Mardani**

Backend and Python developer. Django, AI engineering in progress, local AI and
RAG systems.

- GitHub: [@kingshp2002](https://github.com/kingshp2002)
- Project: [github.com/kingshp2002/devai](https://github.com/kingshp2002/devai)
- Resume: [docs/career/resume.md](docs/career/resume.md)

Persian guide: [README.fa.md](README.fa.md)
