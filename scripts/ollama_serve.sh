#!/usr/bin/env bash
# Start the local Ollama server with settings tuned for a 6.9 GiB / CPU-only box.
# Idempotent: if the server already answers on /api/version, it exits 0.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OLLAMA="$ROOT/.tools/ollama/bin/ollama"
if [[ ! -x "$OLLAMA" ]]; then
  # Fall back to a system-wide installation (e.g. /usr/local/bin/ollama).
  OLLAMA="$(command -v ollama || true)"
fi
HOST="127.0.0.1:11434"
BASE="http://$HOST"

if [[ -z "${OLLAMA:-}" || ! -x "$OLLAMA" ]]; then
  echo "Ollama is not installed. Run scripts/setup_ollama.sh first." >&2
  exit 1
fi

mkdir -p "$ROOT/data/models" "$ROOT/data/logs" "$ROOT/data/run"

# --- RAM discipline ---------------------------------------------------------
export OLLAMA_HOST="$HOST"
# Use the in-repo model store only when it is actually populated; otherwise
# keep the default store so system-installed models stay visible.
if [[ -d "$ROOT/data/models/blobs" ]]; then
  export OLLAMA_MODELS="$ROOT/data/models"
fi
if [[ -d "$ROOT/.tools/ollama/lib/ollama" ]]; then
  export OLLAMA_LIBRARY_PATH="$ROOT/.tools/ollama/lib/ollama"
fi
# Exactly one model resident, one request at a time: no RAM doubling.
export OLLAMA_MAX_LOADED_MODELS=1
export OLLAMA_NUM_PARALLEL=1
export OLLAMA_MAX_QUEUE=4
export OLLAMA_KEEP_ALIVE="${DEVAI_KEEP_ALIVE:-5m}"
export OLLAMA_DEBUG=0

if curl -fsS -m 2 "$BASE/api/version" >/dev/null 2>&1; then
  echo "Ollama already running on $BASE: $(curl -fsS "$BASE/api/version")"
  exit 0
fi

nohup "$OLLAMA" serve >> "$ROOT/data/logs/ollama.log" 2>&1 &
echo $! > "$ROOT/data/run/ollama.pid"

for _ in $(seq 1 60); do
  if curl -fsS -m 2 "$BASE/api/version" 2>/dev/null; then
    echo
    echo "Ollama ready (pid $(cat "$ROOT/data/run/ollama.pid"), log data/logs/ollama.log)"
    exit 0
  fi
  sleep 0.5
done

echo "ERROR: Ollama did not become ready in 30s. Last log lines:" >&2
tail -20 "$ROOT/data/logs/ollama.log" >&2
exit 1
