#!/usr/bin/env bash
# Lightweight health checks for a running DevAI install.
#
#   scripts/healthcheck.sh                 # check the default local URL
#   DEVAI_WEB_URL=http://127.0.0.1:8899 scripts/healthcheck.sh
#
# Exit codes: 0 all checks passed, 1 one or more checks failed, 2 usage problem.
# Uses only curl and the project's own Python; no extra packages.
set -uo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root" || exit 2

base="${DEVAI_WEB_URL:-http://127.0.0.1:8787}"
ollama="${DEVAI_OLLAMA_HOST:-http://127.0.0.1:11434}"
model="${DEVAI_MODEL:-qwen2.5-coder:0.5b}"
python="$root/.venv/bin/python"
[ -x "$python" ] || python="$(command -v python3)"
if [ -z "$python" ]; then
  echo "FAIL python: no interpreter found" >&2
  exit 2
fi

failed=0

pass() { printf 'OK   %s\n' "$1"; }
fail() {
  printf 'FAIL %s\n' "$1" >&2
  failed=$((failed + 1))
}
warn() { printf 'WARN %s\n' "$1"; }

# 1. Python version -----------------------------------------------------------
py_version="$("$python" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null)"
if "$python" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'; then
  pass "python $py_version"
else
  fail "python ${py_version:-unknown} (need >= 3.11)"
fi

# 2. Data directory -----------------------------------------------------------
data_dir="${DEVAI_DATA_DIR:-data}"
case "$data_dir" in /*) data_path="$data_dir" ;; *) data_path="$root/$data_dir" ;; esac
if mkdir -p "$data_path" 2>/dev/null && : >"$data_path/.healthcheck.tmp" 2>/dev/null; then
  rm -f "$data_path/.healthcheck.tmp"
  pass "data dir writable ($data_path)"
else
  fail "data dir not writable ($data_path)"
fi

# 3. Free disk space (model weights need room; 1 GB is the floor) --------------
if command -v df >/dev/null 2>&1; then
  free_gb="$(df -Pk "$data_path" | awk 'NR==2 {printf "%d", $4/1024/1024}')"
  if [ "${free_gb:-0}" -ge 1 ]; then
    pass "disk free ${free_gb} GB"
  else
    fail "disk free ${free_gb:-0} GB (need >= 1 GB)"
  fi
fi

# 4. Web service --------------------------------------------------------------
health="$(curl -fsS --max-time 5 "$base/api/health" 2>/dev/null)"
if printf '%s' "$health" | grep -q '"ok": *true'; then
  pass "web health ($base)"
else
  fail "web health ($base)"
fi

# 5. Engine status: Ollama, model, project ------------------------------------
status_json="$(curl -fsS --max-time 30 "$base/api/status" 2>/dev/null)"
if [ -n "$status_json" ]; then
  # The JSON is passed as an argument: stdin is left free for the interpreter.
  if "$python" -c '
import json, sys

model = sys.argv[1]
try:
    data = json.loads(sys.argv[2])
except ValueError:
    print("FAIL status: response was not JSON", file=sys.stderr)
    sys.exit(1)
ollama = data.get("ollama") or {}
problems = []
if ollama.get("running"):
    print("OK   ollama %s" % ollama.get("version", "?"))
else:
    problems.append("FAIL ollama: not reachable from the server (%s)"
                    % str(ollama.get("error", "?"))[:120])
if (data.get("model") or {}).get("installed"):
    print("OK   model %s" % model)
else:
    problems.append("FAIL model %s: not installed" % model)
project = data.get("project") or {}
if project.get("root"):
    print("OK   project %s (%s files)"
          % (project["root"], (project.get("stats") or {}).get("files", 0)))
for line in problems:
    print(line, file=sys.stderr)
sys.exit(1 if problems else 0)
' "$model" "$status_json"; then
    :
  else
    failed=$((failed + 1))
  fi
else
  fail "status endpoint ($base/api/status)"
fi

# 6. Ollama itself (independent of the web server) ----------------------------
if curl -fsS --max-time 5 "$ollama/api/version" >/dev/null 2>&1; then
  pass "ollama http ($ollama)"
else
  fail "ollama http ($ollama)"
fi

if [ "$failed" -eq 0 ]; then
  echo "RESULT healthy"
  exit 0
fi
echo "RESULT $failed check(s) failed" >&2
exit 1
