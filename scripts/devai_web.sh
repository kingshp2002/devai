#!/usr/bin/env bash
# Start the DevAI local web interface on 127.0.0.1.
#
#   scripts/devai_web.sh                    # project = current workspace root
#   scripts/devai_web.sh --port 8899        # another loopback port
#   scripts/devai_web.sh --no-open          # do not launch a browser
#
# The React bundle is built once (only when web/dist is missing).
# Everything runs locally: no cloud, no public binding.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"

python="$root/.venv/bin/python"
if [ ! -x "$python" ]; then
  python="$(command -v python3)"
fi

if [ ! -f "$root/web/dist/index.html" ]; then
  echo "web/dist is missing — building the interface once…"
  (cd "$root/web" && npm install --no-fund --no-audit && npm run build)
fi

exec "$python" -m devai web "$@"
