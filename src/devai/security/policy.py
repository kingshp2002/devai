"""Security policy: paths, permissions, commands and secret detection.

This module is the single gate every tool goes through.  It answers three
questions and never executes anything itself:

* may this process touch this path? (:meth:`SecurityPolicy.resolve`)
* does this permission need explicit approval? (:meth:`SecurityPolicy.require`)
* is this shell command safe, approvable, or forbidden?
  (:meth:`SecurityPolicy.validate_command`)
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from devai.config import PROJECT_ROOT, Settings, get_settings
from devai.errors import ApprovalDenied, SecurityError


class Permission(StrEnum):
    """Coarse capability levels, ordered by danger."""

    READ = "read"
    WRITE = "write"
    EXEC = "exec"
    DANGEROUS = "dangerous"


@dataclass(slots=True)
class ApprovalRequest:
    """Everything the user needs in order to decide."""

    permission: Permission
    action: str
    detail: str = ""
    path: str | None = None
    command: str | None = None

    def describe(self) -> str:
        parts = [f"[{self.permission.value}] {self.action}"]
        if self.path:
            parts.append(f"path: {self.path}")
        if self.command:
            parts.append(f"command: {self.command}")
        if self.detail:
            parts.append(self.detail.strip())
        return "\n".join(parts)


Approver = Callable[[ApprovalRequest], bool]


def auto_approve(request: ApprovalRequest) -> bool:  # pragma: no cover - trivial
    """Approver used by tests and by ``--yes`` runs."""
    return True


def auto_deny(request: ApprovalRequest) -> bool:
    """Default for non-interactive runs: refuse anything that needs consent."""
    return False


# --------------------------------------------------------------- secrets ----
#: Files that must never be read into a prompt, a log or a report.
SECRET_FILENAMES = {
    ".env",
    ".netrc",
    ".pgpass",
    ".npmrc",
    ".pypirc",
    ".htpasswd",
    "credentials",
    "credentials.json",
    "secrets.json",
    "secrets.yaml",
    "secrets.yml",
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
}
SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".keystore", ".jks", ".asc")
#: Templates are documentation, not secrets.
SECRET_TEMPLATE_SUFFIXES = (".example", ".sample", ".template", ".dist")

_SECRET_TEXT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("aws-access-key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github-token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("openai-key", re.compile(r"\bsk-[A-Za-z0-9]{20,}\b")),
    ("slack-token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b")),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    (
        "assignment",
        re.compile(
            r"(?i)\b(api[_-]?key|secret[_-]?key|access[_-]?token|password|passwd)\b"
            r"\s*[:=]\s*['\"]?[A-Za-z0-9_\-/+.]{8,}"
        ),
    ),
)


def is_secret_path(path: str | Path) -> bool:
    """True for credential stores, key material and ``.env``-style files."""
    p = Path(path)
    name = p.name.lower()
    if name in SECRET_FILENAMES:
        return True
    if name.startswith(".env") and not name.endswith(SECRET_TEMPLATE_SUFFIXES):
        return True
    if any(name.endswith(suffix) for suffix in SECRET_SUFFIXES):
        return True
    return False


# -------------------------------------------------------------- commands ----
@dataclass(slots=True)
class CommandRisk:
    """Classification of a shell command.

    ``argv`` is the exact argument vector that will be executed.  The tool runs
    this list with ``shell=False``, so the text the user approved and the process
    that starts are the same thing: there is no shell left to reinterpret it.
    """

    level: str  # "safe" | "approval" | "blocked"
    reason: str = ""
    permission: Permission = Permission.EXEC
    argv: tuple[str, ...] | None = None

    @property
    def safe(self) -> bool:
        return self.level == "safe"

    @property
    def command_line(self) -> str:
        """The argv as a single string, quoted for display and approval."""
        return shlex.join(self.argv or ())


#: Characters that make the shell interpret more than one plain command.
_SHELL_OPERATORS = ";&|<>`"


def _shell_syntax_problem(text: str) -> str:
    """Reason why ``text`` is not one plain command, or ``""`` when it is.

    This is a scanner, not a regular expression: it walks the string, skips
    quoted regions and escapes, and rejects every construct whose meaning would
    change once a shell sees it.  Anything ambiguous is refused instead of
    guessed, so validation and execution can never disagree.
    """
    quote = ""
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if quote:
            if char == "\\" and quote == '"':
                index += 2
                continue
            if char == quote:
                quote = ""
            index += 1
            continue
        if char in "\"'":
            quote = char
            index += 1
            continue
        if char == "\\":
            index += 2
            continue
        if char in "\n\r\x00":
            return "multi-line commands are not supported; run one command at a time"
        if char in _SHELL_OPERATORS:
            return f"shell operator {char!r} is not supported; run one plain command"
        if char in "()":
            return f"shell grouping {char!r} is not supported"
        if char == "$" and text[index : index + 2] in {"$(", "${"}:
            return "shell expansion is not supported"
        index += 1
    if quote:
        return "unbalanced quote in command"
    return ""


def split_command(command: str) -> list[str]:
    """Parse one plain command into an argv list; raise ``ValueError`` otherwise.

    Every caller that runs a model-proposed command must use this, so the argv it
    executes is exactly the argv that was classified and approved.
    """
    text = command.strip()
    if not text:
        raise ValueError("empty command")
    problem = _shell_syntax_problem(text)
    if problem:
        raise ValueError(problem)
    try:
        parts = shlex.split(text)
    except ValueError as exc:
        raise ValueError(f"unparsable command: {exc}") from exc
    if not parts:
        raise ValueError("empty command")
    return parts


#: Never allowed, even with user approval through this API.
HARD_BLOCKED: tuple[tuple[str, str], ...] = (
    (r"\bsudo\b|\bdoas\b|\bpkexec\b|\bsu\s+-", "privilege escalation"),
    (r"\bmkfs(\.\w+)?\b|\bdd\s+(if|of)=", "raw device write"),
    (r"\b(shutdown|reboot|halt|poweroff)\b", "power state change"),
    (r"\bsystemctl\b|\binit\s+[0-6]\b", "system service control"),
    (r"\b(mount|umount|swapon|swapoff|fdisk|parted)\b", "filesystem/device change"),
    (r"\b(iptables|nft|ufw)\b", "firewall change"),
    (r"\bpasswd\b|\bchpasswd\b|\buseradd\b|\buserdel\b", "account change"),
    (
        r"curl[^|]*\|\s*(sudo\s+)?(ba)?sh|wget[^|]*\|\s*(sudo\s+)?(ba)?sh",
        "download piped into shell",
    ),
    (r">\s*/dev/(sd|nvme|hd|disk)", "raw disk redirect"),
    (r":\(\)\s*\{.*\};?\s*:", "fork bomb"),
    (r"\brm\s+(-[A-Za-z]*[rf][A-Za-z]*\s+)+(/|/\*|~|\$HOME)\s*$", "delete filesystem root/home"),
    (r"--no-preserve-root", "recursive delete with preserve-root disabled"),
    (r"\bhistory\s+-c\b|\bunset\s+HISTFILE\b", "audit trail tampering"),
)

#: Allowed only after explicit approval.
NEEDS_APPROVAL: tuple[tuple[str, str], ...] = (
    (
        r"\bgit\s+(push|reset|clean|checkout|switch|restore|rebase|merge|stash|commit)\b",
        "git mutation",
    ),
    (r"\brm\b|\brmdir\b|\bunlink\b|\bshred\b", "file deletion"),
    (r"\bmv\b|\bcp\b|\binstall\b|\btouch\b|\btruncate\b", "filesystem write"),
    (
        r"\bpip\s+(install|uninstall)|\buv\s+(add|pip)|\bnpm\s+(install|i|uninstall)\b",
        "dependency change",
    ),
    (r"\bchmod\b|\bchown\b|\bchgrp\b", "permission change"),
    (r"\bkill\b|\bpkill\b|\bkillall\b", "process signal"),
    (r"\bdocker\b|\bpodman\b", "container control"),
    (r"\bapt(-get)?\b|\bdnf\b|\bpacman\b|\bsnap\b", "package manager"),
    (r"\bfind\b.*\s-(delete|exec|execdir|ok)\b", "find executing/deleting"),
    (r"\bsed\s+-i\b|\bperl\s+-i\b", "in-place file edit"),
    (r"\bpython[3.]*\s+-c\b", "arbitrary python via -c"),
    (r"\bpython[3.]*\s+-m\s+pip\b", "dependency change"),
    (r"\bnc\b|\bnetcat\b|\bssh\b|\bscp\b|\brsync\b|\bftp\b", "network/remote access"),
    # Pipes, redirection, chaining and command substitution are already refused
    # by the scanner before classification, so they are not repeated here: these
    # patterns run on the parsed argv, where ``grep 'a > b'`` is one argument and
    # must not be read as a redirection.
    # ``.env`` is a file name, not the ``env`` command: require no dot before.
    (r"(?<![.\w])env\b|\bprintenv\b", "environment dump"),
)

#: Read-only commands that need no approval when used plainly.
SAFE_COMMANDS = {
    "ls",
    "pwd",
    "cat",
    "head",
    "tail",
    "wc",
    "grep",
    "rg",
    "tree",
    "date",
    "file",
    "stat",
    "du",
    "df",
    "which",
    "diff",
    "sort",
    "uniq",
    "cut",
    "echo",
    "true",
    "whoami",
    "pytest",
}

SAFE_GIT_SUBCOMMANDS = {
    "status",
    "diff",
    "log",
    "show",
    "branch",
    "rev-parse",
    "ls-files",
    "remote",
    "describe",
    "blame",
}

SAFE_PYTHON_MODULES = {"pytest", "unittest", "compileall", "json.tool", "py_compile"}


def _looks_like_secret_argument(token: str) -> bool:
    cleaned = token.strip("'\"=,:")
    if not cleaned or " " in cleaned:
        return False
    if is_secret_path(cleaned):
        return True
    return any(part.startswith(".env") for part in Path(cleaned).parts)


class SecurityPolicy:
    """Root-scoped, approval-aware policy shared by all tools."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        approver: Approver | None = None,
        base: Path | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        #: Relative paths resolve here, so ``--project other/dir`` stays coherent.
        self.base: Path = Path(base).resolve() if base is not None else PROJECT_ROOT
        self.approver: Approver = approver or (
            auto_approve if not self.settings.require_confirmation else auto_deny
        )

    # --- paths ------------------------------------------------------------
    @property
    def roots(self) -> tuple[Path, ...]:
        return self.settings.allowed_roots

    def is_allowed(self, path: Path) -> bool:
        resolved = path.resolve()
        return any(resolved == root or root in resolved.parents for root in self.roots)

    def resolve(
        self,
        path: str | Path,
        *,
        must_exist: bool = False,
        allow_secret: bool = False,
    ) -> Path:
        """Resolve ``path`` inside the workspace, refusing escapes and secrets."""
        raw = Path(path).expanduser()
        candidate = raw if raw.is_absolute() else self.base / raw
        resolved = candidate.resolve()
        if not self.is_allowed(resolved):
            roots = ", ".join(str(r) for r in self.roots)
            raise SecurityError(f"path outside the workspace: {resolved} (allowed: {roots})")
        if not allow_secret and is_secret_path(resolved):
            raise SecurityError(f"refusing to touch a secret file: {resolved.name}")
        if must_exist and not resolved.exists():
            raise FileNotFoundError(f"no such file: {resolved}")
        return resolved

    def relative(self, path: Path) -> str:
        """Workspace-relative POSIX path used in reports and citations."""
        resolved = path.resolve()
        for root in self.roots:
            if resolved == root or root in resolved.parents:
                return resolved.relative_to(root).as_posix()
        return resolved.as_posix()

    # --- permissions ------------------------------------------------------
    def require(
        self,
        permission: Permission,
        action: str,
        *,
        detail: str = "",
        path: str | Path | None = None,
        command: str | None = None,
    ) -> None:
        """Raise :class:`ApprovalDenied` unless the operation is permitted."""
        if permission is Permission.READ:
            return
        if not self.settings.require_confirmation:
            return
        request = ApprovalRequest(
            permission=permission,
            action=action,
            detail=detail,
            path=str(path) if path is not None else None,
            command=command,
        )
        if not self.approver(request):
            raise ApprovalDenied(f"not approved: {action}")

    # --- commands ---------------------------------------------------------
    def validate_command(self, command: str) -> CommandRisk:
        """Classify a shell command before it is executed.

        The command is first reduced to an argv list (:func:`split_command`), and
        the returned :class:`CommandRisk` carries that same list for execution.
        Classification therefore looks at exactly what will run.
        """
        text = command.strip()
        if not text:
            return CommandRisk("blocked", "empty command")

        try:
            parts = split_command(text)
        except ValueError as exc:
            return CommandRisk("blocked", str(exc))

        argv = tuple(parts)
        # Patterns run on the argv text, never on raw shell syntax.
        lowered = " ".join(parts).lower()
        for pattern, reason in HARD_BLOCKED:
            if re.search(pattern, lowered):
                return CommandRisk("blocked", reason, Permission.DANGEROUS, argv)

        # An explicit path would let a file outside the workspace act as a
        # well-known read-only tool (``/tmp/x/ls`` classified as ``ls``).
        program = parts[0]
        if "/" in program or program.startswith("~") or program != Path(program).name:
            return CommandRisk(
                "blocked",
                "executable paths are not allowed; use a command name",
                Permission.DANGEROUS,
                argv,
            )
        if "=" in program and program.split("=", 1)[0].isidentifier():
            return CommandRisk(
                "blocked",
                "environment assignment is not supported",
                Permission.EXEC,
                argv,
            )
        if any(_looks_like_secret_argument(part) for part in parts):
            return CommandRisk(
                "blocked", "command touches a secret file", Permission.DANGEROUS, argv
            )

        for pattern, reason in NEEDS_APPROVAL:
            if re.search(pattern, lowered):
                return CommandRisk("approval", reason, Permission.EXEC, argv)

        risk = self._classify_program(program, parts[1:])
        return CommandRisk(risk.level, risk.reason, risk.permission, argv)

    def _classify_program(self, program: str, args: Sequence[str]) -> CommandRisk:
        if program == "git":
            sub = next((a for a in args if not a.startswith("-")), "")
            if sub in SAFE_GIT_SUBCOMMANDS:
                return CommandRisk("safe", f"read-only git {sub}")
            return CommandRisk("approval", f"git {sub or '(none)'} is mutating")
        if program in {"python", "python3", "python3.12", "python3.11"}:
            if args[:1] == ["-m"] and args[1:2] and args[1] in SAFE_PYTHON_MODULES:
                return CommandRisk("safe", f"python -m {args[1]}")
            if args[:1] in (["--version"], ["-V"]):
                return CommandRisk("safe", "python version")
            return CommandRisk("approval", "python execution", Permission.EXEC)
        if program == "ruff":
            if "--check" in args or args[:1] == ["check"]:
                return CommandRisk("safe", "ruff check")
            return CommandRisk("approval", "ruff would modify files")
        if program in SAFE_COMMANDS:
            return CommandRisk("safe", "read-only command")
        return CommandRisk("approval", f"{program} is not a known read-only command")

    # --- text scanning ----------------------------------------------------
    def scan_for_secrets(self, text: str) -> list[str]:
        """Names of credential patterns found in ``text`` (never the values)."""
        return [name for name, pattern in _SECRET_TEXT_PATTERNS if pattern.search(text)]
