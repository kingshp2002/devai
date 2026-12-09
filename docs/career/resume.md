# Shapoor Mardani

**Python / Backend Developer · Django · Local AI and RAG Systems**

GitHub: [github.com/kingshp2002](https://github.com/kingshp2002) ·
Project: [github.com/kingshp2002/devai](https://github.com/kingshp2002/devai)

<!-- Add your email, phone, city and LinkedIn here before you send this resume. -->

## Summary

Backend developer focused on Python and Django. I build systems that run on
small hardware and stay understandable: clear modules, typed boundaries, real
tests and a safety layer around anything that writes or executes. Currently
working on local AI: an offline coding assistant with retrieval, approval gates
and verified edits.

## Technical skills

| Area | Skills |
|---|---|
| Languages | Python, TypeScript, SQL, Bash |
| Backend | Django, Django REST Framework, FastAPI, REST API design, WebSockets/SSE |
| AI engineering | Ollama, local LLM inference, RAG (chunking, embeddings, retrieval), prompt and JSON-schema output contracts, evaluation harnesses |
| Data | PostgreSQL, SQLite, schema design, migrations, query optimisation |
| Frontend | React, TypeScript, Vite |
| Tooling | Git, GitHub Actions, Docker, Linux, pytest, Ruff, TypeScript compiler |
| Engineering | Layered architecture, testing strategy, code review, technical writing |

## Selected project

### DevAI — offline AI coding assistant (`Python`, `TypeScript`, `SQLite`, `Ollama`)

A local coding assistant that indexes a repository, answers with file and line
citations, and proposes edits that are never applied without approval.

- Built the full stack: project scanner, import graph, incremental RAG index,
  agent workflow, quality gate, CLI and React web interface over one engine.
- Designed a twelve-stage coding workflow (plan, diff, approve, checkpoint,
  apply, verify, repair, report). A failed verification restores the file
  byte-for-byte.
- Added a safety layer: `READ`/`WRITE`/`EXEC`/`DANGEROUS` permissions, approval
  prompts with deny-by-timeout, audit log, file snapshots and git checkpoints.
- Kept the runtime small: three Python dependencies, a stdlib HTTP server, and a
  measured footprint of ~48 MB for Python and 560 MB for the model while active.
- Wrote 256 automated tests and a lint configuration; the suite needs no model,
  no network and no clock, so CI runs it unchanged on Python 3.11 and 3.12.
- Measured the system instead of guessing: 22.3 tokens/s and 0.56 s to first
  token on a CPU-only i5-13420H laptop with 6.9 GiB of RAM.
- Built a benchmark harness that judges model output by running real Django
  checks. Published the honest result: a 0.5B model verifies 2–3 of 9 tasks.

Repository: <https://github.com/kingshp2002/devai>

## What I focus on

- **Small, readable modules.** One responsibility per file, typed boundaries,
  no hidden global state.
- **Safety around automation.** Anything that writes files or runs commands
  passes a policy check and, in interactive use, a human approval.
- **Evidence over claims.** Numbers come from a benchmark on the machine, with
  the method written down.
- **Documentation as part of the work.** Architecture, trade-offs, known limits
  and deployment steps are in the repository.

## Languages

- Persian — native
- English — professional working proficiency (technical writing and reading)

## Education

<!-- Add your degree, institution and dates here. Nothing is listed by default
because this file must not contain unverified claims. -->

## Links

- GitHub: <https://github.com/kingshp2002>
- DevAI source: <https://github.com/kingshp2002/devai>
- DevAI architecture notes: <https://github.com/kingshp2002/devai/blob/main/docs/architecture.md>
