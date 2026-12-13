# DevAI deployment guide

This guide prepares a machine to run DevAI. It does **not** deploy anything by
itself, and it never exposes the service to a network.

## 1. What DevAI needs at runtime

DevAI is not a normal web app. It needs three things on the same machine:

1. **Ollama** with `qwen2.5-coder:0.5b` installed (local model, ~400 MB RAM
   while loaded, no internet at runtime).
2. **The project files** DevAI edits (the "workspace").
3. **The DevAI processes**: the Python web server on `127.0.0.1` and a built
   React bundle in `web/dist`.

Consequences:

- Shared hosting, PHP hosting and serverless platforms cannot run it: there is
  no persistent process, no local model, and no local filesystem.
- A container without a GPU/CPU budget for Ollama is not enough either; Ollama
  must run as a real process next to DevAI.
- **Recommended architecture: one VPS or workstation, everything on it, access
  through an SSH tunnel.** DevAI keeps its loopback-only design unchanged.

### Why not a public URL

The server deliberately refuses to bind to anything but `127.0.0.1`/`::1`/
`localhost`, and `POST` requests whose `Origin` header is not
`http://127.0.0.1[:port]` or `http://localhost[:port]` are rejected. That is a
security feature, not a bug. Publishing the UI on a public hostname would need
(a) a new allowlist for origins and (b) real authentication. Neither exists, so
do not put DevAI behind a public reverse proxy today.

## 2. Server specifications

Measured on the development machine (i5-13420H, 6.9 GiB RAM, CPU only):

| Resource | Minimum | Recommended |
|---|---|---|
| CPU cores | 4 | 8 (matches `DEVAI_NUM_THREAD`) |
| RAM | 4 GB | 8 GB |
| Disk | 10 GB free | 20 GB free (Ollama runtime ~2.5 GB, model ~0.4 GB, tarballs, data) |
| OS | Ubuntu 24.04+/Debian 12+ | Ubuntu 24.04 LTS |
| Python | 3.12 (3.11–3.14 accepted) | 3.12 |
| Node.js | 18+ (build only) | 20 or 22 LTS |
| Network | loopback only | loopback + SSH |

Measured memory while working: Python ~48 MB peak, Ollama 1,088–1,546 MB peak,
throughput 25.2 tok/s with `num_ctx=4096`, `num_thread=8`.

## 3. Installation

### From the release archive (recommended)

```bash
# verify the file you received
sha256sum -c release/devai-0.1.0.tar.gz.sha256

# unpack and enter
tar -xzf devai-0.1.0.tar.gz -C ~/devai && cd ~/devai

# Python environment and configuration
python3.12 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -e ".[dev]"
cp .env.example .env

# Ollama runtime and model (the only step that downloads)
scripts/setup_ollama.sh
scripts/ollama_serve.sh
.venv/bin/python -m devai models pull qwen2.5-coder:0.5b

# the bundle is already in web/dist; rebuild only after frontend changes
.venv/bin/python -m devai doctor
scripts/healthcheck.sh
```

The archive contains no `.venv`, no `web/node_modules`, no `data/`, no model
weights and no Ollama runtime. `scripts/healthcheck.sh` prints
`RESULT healthy` when Python, the data dir, disk space, the web service, Ollama
and the model are all usable.

### From a source checkout

```bash
# 1. system packages (needs sudo, once)
sudo apt-get update
sudo apt-get install -y python3.12 python3.12-venv curl git zstd unzstd
#    Node.js 20+ only if you build the frontend on the server

# 2. code
git clone <your-repo-url> ~/devai      # or copy this directory
cd ~/devai

# 3. Python environment
python3.12 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -e ".[dev]"      # "." alone is enough at runtime
#    Add the bench extra only if you run the full test suite:
#    .venv/bin/pip install -e ".[dev,bench]"   (Django fixtures)

# 4. configuration
cp .env.example .env                   # edit only if you change ports/paths

# 5. Ollama runtime and model (the only step that downloads)
scripts/setup_ollama.sh                # extracts to .tools/ollama, no sudo
scripts/ollama_serve.sh                # starts 127.0.0.1:11434
.venv/bin/python -m devai models pull qwen2.5-coder:0.5b

# 6. frontend bundle (one time, or after frontend changes)
cd web && npm ci && npm run build && cd ..

# 7. verify
.venv/bin/python -m pytest -q           # needs the bench extra (3 Django tests)
.venv/bin/python -m devai doctor
```

`scripts/devai_web.sh` builds `web/dist` automatically when it is missing.

## 4. Configuration

All settings are optional; see `.env.example`. The values that matter for a
server are:

| Variable | Default | Meaning |
|---|---|---|
| `DEVAI_OLLAMA_HOST` | `http://127.0.0.1:11434` | keep loopback |
| `DEVAI_MODEL` | `qwen2.5-coder:0.5b` | do not change on weak hardware |
| `DEVAI_NUM_CTX` | `4096` | main RAM lever for the KV cache |
| `DEVAI_NUM_THREAD` | `8` | match physical cores |
| `DEVAI_DATA_DIR` | `data` | SQLite, logs, reports, checkpoints, snapshots |
| `DEVAI_WORKSPACE_ROOTS` | empty (= project root) | `:`-separated extra roots |
| `DEVAI_REQUIRE_CONFIRMATION` | `true` | never set to false on a shared box |
| `DEVAI_MIN_FREE_RAM_MB` | `500` | refuse heavy work below this |
| `DEVAI_CHECK_TIMEOUT` | `300` | per check subprocess |

`.env` is git-ignored and must stay that way. The file holds no secrets today,
but the rule exists so it never becomes one.

## 5. Process management (systemd --user)

Run both services as the deployment user, not as root, and not with a public
bind.

`~/.config/systemd/user/devai-ollama.service`:

```ini
[Unit]
Description=Ollama for DevAI (loopback only)
After=network.target

[Service]
Type=simple
WorkingDirectory=%h/devai
Environment=OLLAMA_HOST=127.0.0.1:11434
Environment=OLLAMA_MAX_LOADED_MODELS=1
Environment=OLLAMA_NUM_PARALLEL=1
Environment=OLLAMA_KEEP_ALIVE=5m
ExecStart=%h/devai/.tools/ollama/bin/ollama serve
# If Ollama is installed system-wide instead, use: ExecStart=/usr/local/bin/ollama serve
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
```

`~/.config/systemd/user/devai-web.service`:

```ini
[Unit]
Description=DevAI local web interface
After=network.target devai-ollama.service
Wants=devai-ollama.service

[Service]
Type=simple
WorkingDirectory=%h/devai
ExecStart=%h/devai/.venv/bin/python -m devai web --no-open --port 8787
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now devai-ollama devai-web
loginctl enable-linger "$USER"     # keep them running without a login session
systemctl --user status devai-web
journalctl --user -u devai-web -f
```

Stopping: `systemctl --user stop devai-web devai-ollama`. The SQLite WAL is
flushed on close; do not `kill -9` the web process during a task.

## 6. Access from your laptop (recommended, no TLS needed)

```bash
ssh -N -L 8787:127.0.0.1:8787 user@server
# then open http://127.0.0.1:8787 in your browser
```

The tunnel encrypts the traffic and keeps the service off every network
interface. The `Origin` check keeps working because the browser really is on
`127.0.0.1`.

## 7. Reverse proxy, HTTPS and firewall

Only relevant if you later add authentication and an Origin allowlist to the
code. Until then, do not do this.

For reference, the shape it would take (nginx on the same host, proxying to the
loopback port, SSE buffering off):

```nginx
server {
    listen 443 ssl;
    server_name devai.example.com;
    ssl_certificate     /etc/letsencrypt/live/devai.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/devai.example.com/privkey.pem;

    location / {
        auth_basic "DevAI";
        auth_basic_user_file /etc/nginx/devai.htpasswd;
        proxy_pass http://127.0.0.1:8787;
        proxy_http_version 1.1;
        proxy_set_header Origin http://127.0.0.1:8787;   # see note
        proxy_buffering off;                              # SSE
        proxy_read_timeout 1900s;
    }
}
```

Notes and warnings:

- Rewriting `Origin` defeats the CSRF check, so authentication and a
  `Sec-Fetch-Site`/CSRF token check must be added first. This is why the guide
  recommends the SSH tunnel instead.
- `proxy_buffering off` is required for SSE; `proxy_read_timeout` must exceed
  the 1800 s event-stream cap.
- Firewall: allow SSH only, deny every other inbound port.
  `sudo ufw default deny incoming && sudo ufw allow OpenSSH && sudo ufw enable`.
  Do not open 8787 or 11434.
- Never run the web server with `--host 0.0.0.0`; it will refuse, and that is
  intentional.

## 8. Backup and recovery

Persistent state lives in `data/`:

| Path | Contents | Back up |
|---|---|---|
| `data/db/devai.db` (+ `-wal`, `-shm`) | memory, conversations, audit, index, settings | yes |
| `data/checkpoints/` | restore points for edits | yes |
| `data/snapshots/` | file snapshots before writes | yes |
| `data/reports/`, `data/logs/` | benchmark/eval evidence, logs | optional |
| `data/web/` | project list, task history, prefs | yes |
| `data/models/` | model blobs (only if `OLLAMA_MODELS` points here) | no, re-pull |

SQLite needs a consistent copy: stop the web service first, or use the backup
API.

```bash
systemctl --user stop devai-web
tar czf ~/devai-data-$(date +%F).tar.gz -C ~/devai data/db data/checkpoints data/snapshots data/web
systemctl --user start devai-web
```

Recovery: stop the service, unpack the archive over `~/devai/data`, start it
again. The project files themselves are the user's responsibility; DevAI's
checkpoints can restore files it edited (`devai checkpoint list` →
`devai checkpoint rollback <id>`), but only while the file still matches what
DevAI wrote (use `--force` to overwrite user edits).

Frontend recovery: `cd web && npm ci && npm run build`. If `web/dist` is
missing, the server answers with a page that says how to build it.

## 9. Upgrade and rollback

```bash
cd ~/devai
git pull                                  # code only
.venv/bin/pip install -e ".[dev,bench]"
(cd web && npm ci && npm run build)
systemctl --user restart devai-web
scripts/healthcheck.sh
```

Rollback: check out the previous commit, reinstall, rebuild, restart. The data
directory is forward-compatible (schema versioning is additive); keep the backup
from §8 if you need to go back further.

## 10. Post-deployment checklist

- [ ] `scripts/healthcheck.sh` prints `RESULT healthy`
- [ ] `ss -ltnp | grep -E '8787|11434'` shows only `127.0.0.1`
- [ ] `systemctl --user is-active devai-web devai-ollama` → `active`
- [ ] Browser via SSH tunnel: dashboard, chat, project explorer, approvals work
- [ ] A coding task shows an approval banner and writes nothing when rejected
- [ ] `data/` is writable and included in the backup job
- [ ] Firewall allows SSH only
