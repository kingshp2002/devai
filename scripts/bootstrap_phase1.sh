#!/usr/bin/env bash
# Phase 1 automation: wait for the Ollama archive, install, serve, pull model,
# benchmark. Safe to run repeatedly: every step is idempotent.
#
#   bash scripts/bootstrap_phase1.sh        # run in foreground
#   nohup bash scripts/bootstrap_phase1.sh &  # run detached
#
# Progress: data/logs/bootstrap.log
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOG="$ROOT/data/logs/bootstrap.log"
ARCHIVES=("$ROOT/.tools/ollama-linux-amd64.tar.zst" "$ROOT/ollama-linux-amd64.tar.zst")
MODEL="${DEVAI_MODEL:-qwen2.5-coder:0.5b}"
WAIT_HOURS="${DEVAI_BOOTSTRAP_WAIT_HOURS:-6}"

mkdir -p "$ROOT/data/logs"
exec >> "$LOG" 2>&1

echo
echo "=== bootstrap start $(date -Is) ==="

complete_archive() {
  local candidate
  for candidate in "${ARCHIVES[@]}"; do
    if [[ -s "$candidate" ]] && zstd -t "$candidate" >/dev/null 2>&1; then
      echo "$candidate"
      return 0
    fi
  done
  return 1
}

# --- 1) wait until a valid archive exists (download may still be in flight) ---
deadline=$(( $(date +%s) + WAIT_HOURS * 3600 ))
while true; do
  if archive="$(complete_archive)"; then
    echo "archive verified: $archive ($(stat -c%s "$archive") bytes)"
    break
  fi
  if [[ $(date +%s) -gt $deadline ]]; then
    echo "TIMEOUT: no complete archive after ${WAIT_HOURS}h"
    exit 1
  fi
  biggest=0
  for candidate in "${ARCHIVES[@]}"; do
    [[ -f "$candidate" ]] && size=$(stat -c%s "$candidate") && (( size > biggest )) && biggest=$size
  done
  echo "$(date -Is) waiting for archive... $((biggest / 1024 / 1024)) MB so far"
  sleep 60
done

# --- 2) extract -------------------------------------------------------------
"$ROOT/scripts/setup_ollama.sh" || { echo "FATAL: setup_ollama.sh failed"; exit 1; }

# --- 3) serve ---------------------------------------------------------------
"$ROOT/scripts/ollama_serve.sh" || { echo "FATAL: ollama_serve.sh failed"; exit 1; }

# --- 4) model ---------------------------------------------------------------
if "$ROOT/.tools/ollama/bin/ollama" list | awk '{print $1}' | grep -qx "$MODEL"; then
  echo "$MODEL already present"
else
  echo "pulling $MODEL ..."
  if ! "$ROOT/.tools/ollama/bin/ollama" pull "$MODEL"; then
    echo "FATAL: model pull failed"
    exit 1
  fi
fi

# --- 5) benchmark -----------------------------------------------------------
"$ROOT/.venv/bin/python" "$ROOT/scripts/benchmark_models.py" --models "$MODEL" --runs 2
status=$?
echo "=== bootstrap finished $(date -Is) (benchmark exit $status) ==="
exit $status
