# Contributing to DevAI

Thanks for your interest. DevAI is a small, focused project: a local coding
assistant that runs on a CPU-only laptop. Contributions that keep it small and
reliable are welcome.

## Ground rules

1. **Local only.** No cloud service, no paid API, no telemetry.
2. **Measure, do not guess.** Memory and speed claims need a measurement.
3. **No feature without a test.** A change that adds behaviour needs a test.
4. **Small dependencies.** A new dependency needs a technical reason and a
   measured cost.
5. **Never weaken a test** to get a green run.

## Development setup

```bash
git clone https://github.com/kingshp2002/devai.git
cd devai
python3.12 -m venv .venv
.venv/bin/pip install -e ".[dev,bench]"
cp .env.example .env
(cd web && npm ci && npm run build)
```

You need Ollama with `qwen2.5-coder:0.5b` only for manual runs. The test suite
does not call a model.

## Checks before a pull request

```bash
.venv/bin/python -m pytest -q
.venv/bin/python -m ruff check src tests scripts
(cd web && npm run build)
```

All three must pass. CI runs the same commands.

## Code style

- Python 3.11+, type hints on public functions, `from __future__ import annotations`.
- Line length 100, enforced by Ruff (`E`, `F`, `I`, `UP`, `B`).
- Comments explain *why*, not *what*.
- Frontend: TypeScript strict mode, no new runtime dependencies without a reason.

## Commits

Use a short imperative subject with a prefix:

```
feat: add checkpoint pruning
fix: release the task slot when a run fails
docs: explain the RAG pipeline
test: cover the 404 path for unknown tasks
chore: bump the frontend lockfile
```

One logical change per commit. Describe the reason in the body when it is not
obvious.

## Reporting bugs

Open an issue with:

- what you ran (command or UI action),
- what you expected,
- what happened (log lines from `data/logs/`),
- your OS, Python version, Ollama version and model.

Do not paste secrets, `.env` contents or private file paths.

## Security issues

Do not open a public issue. See [SECURITY.md](SECURITY.md).

## License

By contributing you agree that your work is released under the MIT license.
