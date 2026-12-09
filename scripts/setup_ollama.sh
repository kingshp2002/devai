#!/usr/bin/env bash
# Phase 1: install the local Ollama runtime WITHOUT touching system directories.
# Extracts the official release into .tools/ollama (inside the project).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TOOLS="$ROOT/.tools"
BIN="$TOOLS/ollama/bin/ollama"
URL="https://github.com/ollama/ollama/releases/latest/download/ollama-linux-amd64.tar.zst"

# The archive may sit in .tools/ or in the project root (e.g. a manual download).
ARCHIVE=""
for candidate in "$TOOLS/ollama-linux-amd64.tar.zst" "$ROOT/ollama-linux-amd64.tar.zst"; do
  if [[ -s "$candidate" ]] && zstd -t "$candidate" >/dev/null 2>&1; then
    ARCHIVE="$candidate"
    break
  fi
done

mkdir -p "$TOOLS"

if [[ -x "$BIN" ]]; then
  echo "Ollama already extracted at $BIN"
  "$BIN" --version
  exit 0
fi

if [[ -z "$ARCHIVE" ]]; then
  ARCHIVE="$TOOLS/ollama-linux-amd64.tar.zst"
  echo "Downloading Ollama (~1.06 GB, resumable) ..."
  curl -fL --retry 8 --retry-delay 3 -C - -o "$ARCHIVE" "$URL"
else
  echo "Using verified archive: $ARCHIVE"
fi

echo "Verifying archive integrity ..."
if ! zstd -t "$ARCHIVE" >/dev/null 2>&1; then
  echo "ERROR: $ARCHIVE is corrupt or incomplete. Delete it and re-run." >&2
  exit 1
fi

echo "Extracting ..."
rm -rf "$TOOLS/ollama"
mkdir -p "$TOOLS/ollama"
tar --use-compress-program=unzstd -xf "$ARCHIVE" -C "$TOOLS/ollama"

if [[ ! -x "$BIN" ]]; then
  echo "ERROR: unexpected archive layout:" >&2
  find "$TOOLS/ollama" -maxdepth 3 | head -20 >&2
  exit 1
fi

"$BIN" --version
echo
echo "Done. Start the server with: scripts/ollama_serve.sh"
