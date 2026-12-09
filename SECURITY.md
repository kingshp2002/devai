# Security policy

## Supported versions

| Version | Supported |
|---|---|
| 0.1.x | yes |

## Reporting a vulnerability

Please do not open a public issue for a security problem.

Send a private report to the maintainer through GitHub:
<https://github.com/kingshp2002> (open a private security advisory on the
repository, or contact the profile directly).

Include:

- the affected version or commit,
- the steps to reproduce,
- the impact you expect,
- any suggested fix.

You get an answer as soon as possible. Please give time for a fix before you
publish details.

## Security model (what DevAI does and does not protect)

DevAI is a **single-user, local tool**. It is not a multi-tenant service.

What it enforces:

- The web server binds to `127.0.0.1` only. A non-loopback bind is refused.
- `POST` requests with a non-local `Origin` header are rejected (CSRF guard).
- Every `WRITE` and `EXEC` tool call needs an explicit approval. There is no
  auto-approve flag in the web app.
- An approval that gets no answer is denied after 300 seconds.
- File paths resolve inside the selected project. `..` escapes, secret paths
  (`.env`, keys, `.git`) and NUL bytes are refused.
- Dangerous shell commands are blocked before approval is requested.
- Request bodies are capped at 1 MB. Unknown routes return `404`.
- Errors return a type name, never a traceback.
- Responses carry `X-Content-Type-Options: nosniff`, `Referrer-Policy:
  no-referrer` and `X-Frame-Options: DENY`.

What it does **not** provide:

- No authentication and no TLS. Do not expose the port to a network.
- No sandbox around the model output. The approval gate is the control.
- No protection against a malicious local user with access to your account.

Remote access is supported through an SSH tunnel only:

```bash
ssh -N -L 8787:127.0.0.1:8787 user@server
```

## Secrets

`.env` is git-ignored. Logs redact secrets. The project stores no API keys:
the model runs locally through Ollama.
