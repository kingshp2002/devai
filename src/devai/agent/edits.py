"""Structured edits: plan -> validate -> diff -> approval -> apply.

The model never writes files directly in the workflow.  It proposes a JSON edit
plan; this module turns it into concrete before/after text, validates paths,
baselines and Python syntax, and only then writes — with a checkpoint taken by
the caller and an approval grant that must match the diff that was shown.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from devai.agent.schemas import ImplementationPlan
from devai.agent.targeting import TargetDecision, reject_reason
from devai.config import Settings
from devai.errors import SecurityError
from devai.gitops.checkpoints import CheckpointManager
from devai.quality.checks import (
    check_local_import_names,
    duplicate_definitions,
    module_level_names,
    validate_syntax,
)
from devai.security.policy import is_secret_path
from devai.tools.base import ToolContext
from devai.utils.atomic_io import atomic_write_text


@dataclass(slots=True)
class Edit:
    path: str
    action: str  # write | replace | replace_lines
    new: str = ""
    old: str = ""
    summary: str = ""
    start_line: int = 0
    end_line: int = 0

    @property
    def content(self) -> str:
        return self.new


@dataclass(slots=True)
class EditPlan:
    edits: list[Edit] = field(default_factory=list)
    summary: str = ""
    raw: str = ""

    def paths(self) -> list[str]:
        seen: list[str] = []
        for edit in self.edits:
            if edit.path not in seen:
                seen.append(edit.path)
        return seen


@dataclass(slots=True)
class PreparedEdit:
    edit: Edit
    path: str
    target: Path
    existed: bool
    old_text: str
    new_text: str
    diff: str
    baseline: str


@dataclass(slots=True)
class ApprovalGrant:
    """Proof that the user approved exactly this diff."""

    digest: str
    action: str


@dataclass(slots=True)
class ApplyReport:
    applied: list[str] = field(default_factory=list)
    created: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    diff: str = ""
    checkpoint_id: str = ""

    @property
    def ok(self) -> bool:
        return not self.errors and bool(self.applied or self.created)

    def as_text(self) -> str:
        lines = [f"applied {len(self.applied)} change(s), created {len(self.created)} file(s)"]
        lines += [f"  changed {path}" for path in self.applied]
        lines += [f"  created {path}" for path in self.created]
        lines += [f"  ERROR {error}" for error in self.errors]
        return "\n".join(lines)

    def to_dict(self) -> dict[str, object]:
        return {
            "applied": self.applied,
            "created": self.created,
            "errors": self.errors,
            "checkpoint": self.checkpoint_id,
        }


# ------------------------------------------------------------------ parse ----
def _normalise_edit_dict(item: dict[str, Any]) -> dict[str, Any]:
    """Repair one unambiguous schema mismatch instead of rejecting the plan.

    Small models answer a line-range intent with ``"action": "replace"`` but no
    ``old`` snippet.  When a start line is present the intent is unambiguous, so
    it is treated as ``replace_lines``; everything else is still rejected.
    """
    action = str(item.get("action") or "")
    has_old = bool(item.get("old") or item.get("find"))
    start = item.get("start_line") or item.get("start") or 0
    if not has_old and start and action in {"", "replace"}:
        return {**item, "action": "replace_lines"}
    return item


def _normalise_payload(payload: Any) -> Any:
    if isinstance(payload, dict):
        for key in ("edits", "changes", "files"):
            items = payload.get(key)
            if isinstance(items, list):
                payload = {
                    **payload,
                    key: [
                        _normalise_edit_dict(item) if isinstance(item, dict) else item
                        for item in items
                    ],
                }
    elif isinstance(payload, list):
        payload = [
            _normalise_edit_dict(item) if isinstance(item, dict) else item for item in payload
        ]
    return payload


def parse_edit_plan(payload: Any) -> EditPlan:
    """Accept ``{edits: [...]}``, a bare list, or ``{files: [...]}`` variants."""
    summary = ""
    raw_edits: Any = []
    if isinstance(payload, dict):
        summary = str(payload.get("summary") or payload.get("plan") or "")
        raw_edits = payload.get("edits") or payload.get("changes") or payload.get("files") or []
    elif isinstance(payload, list):
        raw_edits = payload
    if not isinstance(raw_edits, list):
        raise ValueError("edit plan must be a list of edits")

    edits: list[Edit] = []
    for item in raw_edits[:12]:
        if not isinstance(item, dict):
            continue
        path = str(item.get("path") or item.get("file") or "").strip()
        if not path:
            continue
        content = item.get("new") if item.get("new") is not None else item.get("content")
        old = item.get("old")
        if old is None and content is not None and path:
            action = "replace" if item.get("find") else "write"
        else:
            action = "replace" if old is not None else "write"
        if item.get("find") is not None and old is None:
            old = item.get("find")
            action = "replace"
        action = str(item.get("action") or action)
        if action not in {"replace", "write", "replace_lines"}:
            action = "replace" if old is not None else "write"
        if action == "replace" and not old and (item.get("start_line") or item.get("start")):
            action = "replace_lines"
        edits.append(
            Edit(
                path=path,
                action=action,
                new="" if content is None else str(content),
                old="" if old is None else str(old),
                summary=str(item.get("summary", ""))[:200],
                start_line=int(item.get("start_line") or item.get("start") or 0),
                end_line=int(item.get("end_line") or item.get("end") or 0),
            )
        )
    if not edits:
        raise ValueError("edit plan contains no usable edits (each needs path + new content)")
    return EditPlan(edits=edits, summary=summary[:400], raw=json.dumps(payload)[:2000])


# ------------------------------------------------------------------ paths ----
# Models like to echo retrieval citations (``shop/views.py:6-10 (function, x)``)
# where a path is expected.  Unwrap the real file name and refuse anything that
# still looks like a citation, a URL or several lines.
_CITED_PATH = re.compile(r"^(?P<path>[^:\n]+?)\s*(?::\d+(?:\s*-\s*\d+)?)?\s*(?:\(.*\))?\s*$")


def clean_edit_path(raw: str) -> str:
    """Return the file path from a possibly cited string, or raise ``ValueError``."""
    text = (raw or "").strip().strip("`\"'")
    if not text:
        raise ValueError("empty path")
    match = _CITED_PATH.match(text)
    path = (match.group("path") if match else text).strip()
    if path.startswith("./"):
        path = path[2:]
    if not path:
        raise ValueError(f"cannot read a file path from {raw!r}")
    if ":" in path or "\n" in path:
        raise ValueError(f"unsupported path syntax: {raw!r}")
    return path


def plan_from_payload(payload: Any) -> EditPlan:
    """Validate a model reply against :class:`ImplementationPlan`.

    Raises ``pydantic.ValidationError`` when the object is structurally wrong; the
    workflow turns that into a bounded retry instead of writing anything.
    """
    plan = ImplementationPlan.model_validate(_normalise_payload(payload))
    return EditPlan(
        edits=[
            Edit(
                path=edit.path,
                action=edit.action,
                new=edit.new,
                old=edit.old,
                summary=edit.summary[:200],
                start_line=edit.start_line,
                end_line=edit.end_line,
            )
            for edit in plan.edits
        ],
        summary=plan.summary[:400],
        raw=json.dumps(payload)[:2000],
    )


# ---------------------------------------------------------------- prepare ----
def _unified(old: str, new: str, path: str) -> str:
    import difflib

    return "".join(
        difflib.unified_diff(
            old.splitlines(keepends=True),
            new.splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
            n=3,
        )
    )


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _looks_like_json_edit(text: str) -> bool:
    """A model sometimes writes its JSON reply *into* the file it edits."""
    stripped = text.strip()
    return stripped.startswith("{") and '"edits"' in stripped[:400]


def _is_placeholder(text: str) -> bool:
    """``"..."``, ``"<...>"`` and similar stubs are not source code."""
    stripped = text.strip()
    if not stripped or stripped in {"...", "…", "<...>", "TODO", "<TODO>"}:
        return True
    return not any(character.isalnum() for character in stripped)


def prepare_plan(
    plan: EditPlan,
    context: ToolContext,
    *,
    targets: TargetDecision | None = None,
) -> tuple[list[PreparedEdit], list[str]]:
    """Validate every edit and compute the exact diff before anything is written.

    Several edits may target the same file.  They are applied in order to an
    in-memory copy, so a small model can add an import, a field and a method as
    three separate edits instead of being rejected for not merging them itself.
    Nothing is written when any edit of that file fails validation.

    ``targets`` is the deterministic file selection from
    :mod:`devai.agent.targeting`; when it is confident, an edit to any other file
    (or a new file the task never asked for) is rejected here, before writing.
    """
    problems: list[str] = []
    groups: dict[str, list[Edit]] = {}
    resolved: dict[str, Path] = {}
    existed: dict[str, bool] = {}
    originals: dict[str, str] = {}

    for edit in plan.edits:
        try:
            target = context.policy.resolve(clean_edit_path(edit.path))
        except (SecurityError, FileNotFoundError, ValueError) as exc:
            problems.append(f"{edit.path}: {exc}")
            continue
        rel = context.policy.relative(target)
        if target.is_dir():
            problems.append(f"{rel}: is a directory")
            continue
        if not target.parent.exists():
            problems.append(f"{rel}: parent directory does not exist")
            continue
        if is_secret_path(target):
            problems.append(f"{rel}: refusing to edit a secret file")
            continue
        file_exists = target.is_file()
        if targets is not None:
            reason = reject_reason(targets, rel, exists=file_exists)
            if reason:
                problems.append(f"{rel}: {reason}")
                continue
        if rel not in groups:
            try:
                text = target.read_text(encoding="utf-8", errors="replace") if file_exists else ""
            except OSError as exc:
                problems.append(f"{rel}: cannot read ({exc})")
                continue
            groups[rel] = []
            resolved[rel] = target
            existed[rel] = file_exists
            originals[rel] = text
        groups[rel].append(edit)

    prepared: list[PreparedEdit] = []
    for rel, edits in groups.items():
        target = resolved[rel]
        old_text = originals[rel]
        current = old_text
        failed = False
        used_ranges: list[tuple[int, int]] = []

        for index, edit in enumerate(edits, start=1):
            where = rel if len(edits) == 1 else f"{rel} (edit {index})"
            candidate: str | None = None
            action = edit.action
            if not existed[rel] and targets is not None and rel in targets.new_files:
                # A file the task asks to create can only be written in full; a
                # snippet/range action on it carries the same intent, so treat it
                # as `write` instead of rejecting an otherwise usable plan.
                action = "write"

            if action == "replace":
                if not existed[rel]:
                    problems.append(f"{where}: file does not exist (use write)")
                    failed = True
                elif not edit.old:
                    problems.append(f"{where}: replace needs `old`")
                    failed = True
                else:
                    occurrences = current.count(edit.old)
                    if occurrences == 0:
                        problems.append(f"{where}: `old` snippet not found (whitespace must match)")
                        failed = True
                    elif occurrences > 1:
                        problems.append(f"{where}: `old` appears {occurrences} times; add context")
                        failed = True
                    else:
                        candidate = current.replace(edit.old, edit.new, 1)
            elif action == "replace_lines":
                if not existed[rel]:
                    problems.append(f"{where}: file does not exist (use write)")
                    failed = True
                else:
                    lines = current.splitlines(keepends=True)
                    total = len(lines)
                    start = max(1, edit.start_line)
                    end = edit.end_line
                    if end == total + 1:
                        # Off-by-one when appending after the last line; the intent
                        # (insert at the end) is unambiguous, so clamp instead of
                        # discarding an otherwise valid plan.
                        end = total
                    if end > total:
                        problems.append(
                            f"{where}: end_line {edit.end_line} is past the end of the file "
                            f"({total} lines)"
                        )
                        failed = True
                    elif start > total + 1 or (start > end and start != total + 1):
                        problems.append(
                            f"{where}: invalid line range ({start}-{edit.end_line}) "
                            f"for a file with {total} lines"
                        )
                        failed = True
                    elif any(
                        start <= other_end and end >= other_start
                        for other_start, other_end in used_ranges
                    ):
                        problems.append(
                            f"{where}: line range {start}-{end} overlaps another edit of "
                            "the same file; use one edit per region"
                        )
                        failed = True
                    else:
                        used_ranges.append((start, end))
                        replacement = edit.new
                        if not replacement.endswith("\n") and (
                            lines[end:] or current.endswith("\n")
                        ):
                            replacement += "\n"
                        candidate = (
                            "".join(lines[: start - 1])
                            + replacement
                            + "".join(lines[end:])
                        )
            elif not edit.new.strip() or _is_placeholder(edit.new):
                problems.append(
                    f"{where}: refusing to write an empty or placeholder file; "
                    "write the real code"
                )
                failed = True
            elif (
                not existed[rel]
                and targets is not None
                and targets.required
                and not (set(module_level_names(edit.new) or ()) & set(targets.required))
            ):
                problems.append(
                    f"{where}: the new file must define "
                    + " or ".join(targets.required[:4])
                    + " (the names the task asks for)"
                )
                failed = True
            else:
                candidate = edit.new

            if failed:
                break
            if candidate is None:
                failed = True
                break
            if candidate == current:
                problems.append(f"{where}: edit does not change the file")
                failed = True
                break
            if "```" in candidate and "```" not in current:
                problems.append(
                    f"{where}: the new text contains a markdown code fence; "
                    "write source code, not a chat reply"
                )
                failed = True
                break
            if _looks_like_json_edit(candidate) and not _looks_like_json_edit(current):
                problems.append(
                    f"{where}: the new text is a JSON edit plan, not source code"
                )
                failed = True
                break
            if target.suffix == ".py":
                ok, message = validate_syntax(candidate, str(target))
                if not ok:
                    problems.append(f"{where}: syntax error after edit ({message})")
                    failed = True
                    break
                # A weak model likes to import names that do not exist.  When the
                # imported module is a local project file, verify the names are
                # really defined there before anything is written.
                bad_imports = check_local_import_names(candidate, target, context.project_root)
                if bad_imports:
                    problems.extend(f"{where}: {problem}" for problem in bad_imports)
                    failed = True
                    break
                # A full-file rewrite can silently append a second definition of a
                # class that already exists; the file still parses, so only an AST
                # comparison catches it.
                new_duplicates = duplicate_definitions(candidate) - duplicate_definitions(
                    current
                )
                if new_duplicates:
                    problems.append(
                        f"{where}: would define "
                        + ", ".join(sorted(new_duplicates))
                        + " more than once; edit the existing definition instead"
                    )
                    failed = True
                    break
            current = candidate

        if failed:
            continue
        if current == old_text:
            problems.append(f"{rel}: edit does not change the file")
            continue
        prepared.append(
            PreparedEdit(
                edit=edits[0],
                path=rel,
                target=target,
                existed=existed[rel],
                old_text=old_text,
                new_text=current,
                diff=_unified(old_text, current, rel),
                baseline=_digest(old_text) if existed[rel] else "",
            )
        )
    return prepared, problems


def plan_diff(prepared: list[PreparedEdit]) -> str:
    return "\n".join(item.diff for item in prepared)


def plan_digest(prepared: list[PreparedEdit]) -> str:
    return _digest(plan_diff(prepared))


# ------------------------------------------------------------------ apply ----
def apply_prepared(
    prepared: list[PreparedEdit],
    context: ToolContext,
    *,
    grant: ApprovalGrant | None,
    checkpoint: CheckpointManager | None = None,
    checkpoint_id: str = "",
) -> ApplyReport:
    """Write prepared edits; requires a grant matching the approved diff."""
    report = ApplyReport(checkpoint_id=checkpoint_id)
    if not prepared:
        report.errors.append("nothing to apply")
        return report
    if grant is None or grant.digest != plan_digest(prepared):
        raise SecurityError("edits were not approved (approval digest mismatch)")

    # Phase 1: verify every baseline and take every snapshot.  A plan is applied
    # all-or-nothing: one stale file means no file is touched.
    ready: list[PreparedEdit] = []
    blocked = False
    for item in prepared:
        if item.existed:
            try:
                current = _digest(item.target.read_text(encoding="utf-8", errors="replace"))
            except OSError as exc:
                report.errors.append(f"{item.path}: cannot re-read before writing ({exc})")
                blocked = True
                continue
            if current != item.baseline:
                report.errors.append(
                    f"{item.path}: changed on disk after planning; not overwriting"
                )
                blocked = True
                continue
            try:
                context.snapshots.snapshot_file(
                    item.target, root=context.project_root, reason=f"workflow {item.path}"
                )
            except OSError as exc:
                report.errors.append(f"{item.path}: snapshot failed ({exc})")
                blocked = True
                continue
        ready.append(item)
    if blocked:
        report.errors.append("nothing was written: the edit plan is applied all-or-nothing")
        return report

    # Phase 2: write.  If any write fails, restore everything this call wrote.
    done: list[PreparedEdit] = []
    for item in ready:
        try:
            atomic_write_text(item.target, item.new_text)
        except OSError as exc:
            report.errors.append(f"{item.path}: write failed ({exc})")
            for previous in reversed(done):
                try:
                    if previous.existed:
                        atomic_write_text(previous.target, previous.old_text)
                    else:
                        previous.target.unlink(missing_ok=True)
                except OSError as restore_exc:  # pragma: no cover - disk failure
                    report.errors.append(
                        f"{previous.path}: automatic restore failed ({restore_exc})"
                    )
            report.errors.append("the partial write was reverted; no edit was kept")
            return report
        done.append(item)
        if item.existed:
            report.applied.append(item.path)
        else:
            report.created.append(item.path)
        secrets = context.policy.scan_for_secrets(item.new_text)
        if secrets:
            report.errors.append(f"{item.path}: written but contains possible secrets: {secrets}")

    written = [*report.applied, *report.created]
    if checkpoint is not None and checkpoint_id and written:
        checkpoint.note_written(checkpoint_id, written)
    report.diff = "\n".join(item.diff for item in prepared if item.path in written)
    return report


def describe_plan(plan: EditPlan) -> str:
    lines = [f"plan: {plan.summary or '(no summary)'}"]
    for edit in plan.edits:
        lines.append(f"  {edit.action:8} {edit.path}  {edit.summary}")
    return "\n".join(lines)


def settings_checkpoint_manager(context: ToolContext, settings: Settings) -> CheckpointManager:
    return CheckpointManager(
        context.project_root,
        settings.data_path / "checkpoints",
        max_checkpoints=settings.checkpoint_limit,
    )
