"""The reliable coding workflow: plan, show, approve, edit, test, repair, report.

This is deliberately *not* a free-form tool loop.  A small local model is much
more dependable when each step is explicit and the state between steps lives in
Python rather than in the prompt:

1. understand the task and scan the project,
2. retrieve a small dependency-aware context (never the whole project),
3. identify affected components through the import graph,
4. write a short plan,
5. propose a structured edit plan,
6. show the diff,
7. ask for approval,
8. take a checkpoint and apply the edits,
9. run quality checks and tests,
10. analyse failures and propose corrections (bounded),
11. produce the final diff and report.

Any step may end the run with an honest status; nothing is reported as working
unless the check actually ran.
"""

from __future__ import annotations

import logging
import re
import resource
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from devai.agent.edits import (
    ApprovalGrant,
    apply_prepared,
    plan_diff,
    plan_digest,
    plan_from_payload,
    prepare_plan,
    settings_checkpoint_manager,
)
from devai.agent.loop import EventCallback
from devai.agent.prompts import (
    CHAT_SYSTEM,
    EDIT_PROMPT,
    EDIT_RETRY_PROMPT,
    PLAN_PROMPT,
    REPAIR_PROMPT,
    untrusted_context,
)
from devai.agent.schemas import ImplementationPlan, schema_for
from devai.agent.targeting import TargetDecision, resolve_targets
from devai.config import Settings, get_settings
from devai.django_migrations import (
    MigrationError,
    apps_from_output,
    check_migrations,
    create_migrations,
    propose_migrations,
    test_database_is_safe,
    validate_migrations,
)
from devai.errors import ApprovalDenied, DevAIError
from devai.gitops.checkpoints import CheckpointManager
from devai.gitops.repo import GitRepo
from devai.llm.base import ChatMessage, GenerationResult, LLMProvider, extract_json
from devai.memory.store import MemoryStore
from devai.project.django import DjangoProfile, apps_for_files, detect_django
from devai.project.imports import ImportGraph, build_import_graph
from devai.project.scanner import ProjectProfile, scan_project
from devai.quality.checks import (
    QualityReport,
    detect_test_command,
    failure_signature,
    module_level_names,
    run_quality,
    run_tests,
)
from devai.rag.context import ContextBuilder, ContextBundle
from devai.rag.retriever import Retriever
from devai.security.policy import Permission
from devai.testintel import (
    TestTarget,
    choose_test_target,
    targeted_test_command,
    test_write_directive,
)
from devai.tools.base import ToolContext
from devai.utils.tokens import estimate_tokens, truncate_to_tokens

logger = logging.getLogger("devai.workflow")


def _outcome_for(report: WorkflowReport) -> str:
    """Map a final status to an explicit outcome for every early exit path."""
    status = report.status
    if status == "done":
        return "completed" if report.verified else "verification_failed"
    if status == "denied":
        return "approval_denied"
    if status == "no-edits":
        return "no_changes"
    if status == "dry-run":
        return "dry_run"
    text = report.error.lower()
    if status == "error" and any(
        word in text for word in ("timed out", "timeout", "exceeded")
    ):
        return "timeout"
    if status == "failed":
        return "verification_failed" if report.files_changed else "no_changes"
    return "execution_error"


def _one_line(exc: Exception, limit: int = 300) -> str:
    """Compress a (often multi-line) pydantic/JSON error into one prompt-safe line."""
    return " ".join(str(exc).split())[:limit]


_FILE_MENTION = re.compile(r"[\w./-]+\.(?:py|js|ts|tsx|jsx|html|toml|json|md|ya?ml)")
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{3,}")
_TEST_HINTS = re.compile(
    r"\b(tests?|testing|failing|failed|failure|bug|broken|error|traceback|fix)\b",
    re.IGNORECASE,
)
_TEST_WRITE_HINTS = re.compile(
    r"\b(write|add|create|generate)\b[^.\n]{0,60}\btests?\b", re.IGNORECASE
)
_SKIP_DIRS = {".venv", "venv", "node_modules", "__pycache__", ".git", ".mypy_cache"}


def numbered_file(rel: str, text: str) -> str:
    """A whole file with real line numbers, so a weak model can name a range."""
    lines = text.splitlines()
    body = "\n".join(f"{index:>4} | {line}" for index, line in enumerate(lines, 1))
    return f"--- {rel}:1-{max(1, len(lines))} (full file, line numbers on the left) ---\n{body}"


#: Coarse status kept for the API/UI.
CHECK_STATUSES = ("done", "dry-run", "denied", "failed", "no-edits", "error")

#: Explicit result of the run.  ``status`` says how the run ended; ``outcome``
#: says what was actually achieved, so a generated answer can never be read as a
#: successful code change.
OUTCOMES = (
    "completed",  # edits applied and verification ran and passed
    "partially_completed",  # some files changed, verification incomplete
    "verification_failed",  # edits applied, checks failed (or never ran)
    "no_changes",  # nothing was written
    "approval_denied",
    "execution_error",
    "timeout",
    "dry_run",
)

Printer = Callable[[str], None]
Progress = Callable[[str], None]


@dataclass(slots=True)
class WorkflowStep:
    name: str
    status: str = "ok"  # ok | fail | skipped
    detail: str = ""
    seconds: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class WorkflowReport:
    task: str
    status: str = "failed"
    ok: bool = False
    steps: list[WorkflowStep] = field(default_factory=list)
    plan: str = ""
    answer: str = ""
    diff: str = ""
    files_changed: list[str] = field(default_factory=list)
    checks: list[dict[str, Any]] = field(default_factory=list)
    checkpoint_id: str = ""
    retries: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    seconds: float = 0.0
    peak_rss_mb: float = 0.0
    error: str = ""
    #: True only when checks really ran and passed.
    verified: bool = False
    #: One of :data:`OUTCOMES` (filled in on every exit path).
    outcome: str = ""
    context: dict[str, Any] = field(default_factory=dict)

    def add(self, name: str, status: str, detail: str = "", seconds: float = 0.0) -> None:
        self.steps.append(
            WorkflowStep(name=name, status=status, detail=detail[:2000], seconds=round(seconds, 2))
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "task": self.task,
            "status": self.status,
            "outcome": self.outcome or self.status,
            "ok": self.ok,
            "verified": self.verified,
            "plan": self.plan,
            "answer": self.answer,
            "diff": self.diff,
            "files_changed": self.files_changed,
            "checks": self.checks,
            "checkpoint": self.checkpoint_id,
            "retries": self.retries,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "seconds": round(self.seconds, 2),
            "peak_rss_mb": round(self.peak_rss_mb, 1),
            "error": self.error,
            "context": self.context,
            "steps": [step.to_dict() for step in self.steps],
        }

    def as_text(self) -> str:
        label = self.status
        if self.outcome and self.outcome != self.status:
            label = f"{self.status}/{self.outcome}"
        lines = [f"workflow: {label} ({'ok' if self.ok else 'not ok'})"]
        for step in self.steps:
            mark = {"ok": "ok", "fail": "FAIL", "skipped": "skip"}.get(step.status, step.status)
            first = step.detail.splitlines()[0][:160] if step.detail else ""
            lines.append(f"  [{mark:4}] {step.name}: {first}")
        if self.files_changed:
            lines.append("changed: " + ", ".join(self.files_changed))
        if self.checkpoint_id:
            lines.append(f"checkpoint: {self.checkpoint_id}")
        lines.append(
            f"tokens: {self.prompt_tokens} prompt + {self.completion_tokens} completion | "
            f"retries: {self.retries} | {self.seconds:.1f}s | {self.peak_rss_mb:.0f} MB peak"
        )
        if self.error:
            lines.append(f"error: {self.error}")
        return "\n".join(lines)


class CodingWorkflow:
    """Bounded plan/approve/apply/verify loop for one coding task."""

    def __init__(
        self,
        provider: LLMProvider,
        context: ToolContext,
        *,
        retriever: Retriever | None = None,
        memory: MemoryStore | None = None,
        settings: Settings | None = None,
        model: str | None = None,
        max_repairs: int | None = None,
        keep_failed: bool | None = None,
        on_event: EventCallback | None = None,
        printer: Printer | None = None,
    ) -> None:
        self.provider = provider
        self.context = context
        self.retriever = retriever
        self.memory = memory
        self.settings = settings or get_settings()
        self.model = model
        self.max_repairs = (
            self.settings.workflow_max_repairs if max_repairs is None else max_repairs
        )
        self.keep_failed = (
            self.settings.workflow_keep_failed if keep_failed is None else keep_failed
        )
        self.on_event = on_event
        self.printer = printer or (lambda text: None)
        self._graph: ImportGraph | None = None
        self._bundle: ContextBundle | None = None
        self._django: DjangoProfile | None = None
        self._test_target: TestTarget | None = None
        self._prompt_tokens = 0
        self._completion_tokens = 0

    # --- public -----------------------------------------------------------
    def run(self, task: str, *, dry_run: bool = False) -> WorkflowReport:
        started = time.perf_counter()
        report = WorkflowReport(task=task.strip())
        if not report.task:
            report.status = "error"
            report.error = "empty task"
            return report

        self._emit("start", {"task": report.task})
        try:
            self._execute(report, dry_run=dry_run)
        except ApprovalDenied as exc:
            report.status = "denied"
            report.ok = False
            report.error = str(exc)
            report.add("approval", "fail", str(exc))
        except DevAIError as exc:
            report.status = "error"
            report.error = str(exc)
            report.add("error", "fail", str(exc))
        except Exception as exc:  # never crash the CLI with a stack trace
            logger.exception("workflow crashed")
            report.status = "error"
            report.error = f"{type(exc).__name__}: {exc}"
            report.add("error", "fail", report.error)

        if not report.outcome:
            # Every path that returns early keeps its reason in ``status``; this
            # maps that to an explicit outcome instead of guessing "done".
            report.outcome = _outcome_for(report)
        report.seconds = time.perf_counter() - started
        report.prompt_tokens = self._prompt_tokens
        report.completion_tokens = self._completion_tokens
        report.peak_rss_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
        self._emit("done", report.to_dict())
        return report

    # --- pipeline ---------------------------------------------------------
    def _execute(self, report: WorkflowReport, *, dry_run: bool) -> None:
        profile, context_text, dependencies = self._understand(report)
        if report.status == "error":
            return

        diagnostics = self._diagnose(report, report.task)
        if diagnostics:
            context_text = (context_text + "\n\n" + diagnostics).strip()

        plan = self._plan(report, profile, context_text, dependencies)

        target = self._select_test_target(report, report.task, plan)
        if target is not None:
            directive = test_write_directive(
                target,
                existing_content=self._test_file_text(target),
                line_count=self._test_file_lines(target),
            )
            context_text = (context_text + "\n\n" + directive).strip()

        targets = self._resolve_targets(report, report.task, plan, target)
        expanded = self._expand_context(
            report, report.task, plan, extra=[*targets.files, *targets.new_files]
        )
        if expanded:
            context_text = (context_text + "\n\n" + expanded).strip()
        if targets.confident:
            context_text = (context_text + "\n\n" + targets.as_prompt()).strip()

        prepared, problems = self._propose(
            report,
            plan,
            context_text,
            dependencies,
            test_target=target,
            targets=targets,
        )
        if prepared is None:
            self._migration_fallback(report)
            return

        diff = plan_diff(prepared)
        report.diff = diff
        report.add(
            "show-diff", "ok", f"{len(prepared)} file(s), {len(diff.splitlines())} diff lines"
        )
        self._emit("diff", {"diff": diff, "files": [item.path for item in prepared]})
        self.printer("\nPlanned changes:\n" + diff)

        report.files_changed = [item.path for item in prepared]
        if dry_run:
            report.status = "dry-run"
            report.outcome = "dry_run"
            report.ok = True
            report.verified = False
            report.answer = "dry run: no files were written, nothing was verified"
            report.add("approval", "skipped", "dry run")
            return

        try:
            self.context.policy.require(
                Permission.WRITE,
                f"apply {len(prepared)} edit(s)",
                detail=diff[:4000],
            )
        except ApprovalDenied as exc:
            report.status = "denied"
            report.outcome = "approval_denied"
            report.error = str(exc)
            report.add("approval", "fail", "not approved; nothing was written")
            return
        report.add("approval", "ok", f"{len(prepared)} edit(s) approved")

        checkpoints = settings_checkpoint_manager(self.context, self.settings)
        checkpoint = checkpoints.create(
            f"workflow: {report.task[:60]}", paths=[item.path for item in prepared]
        )
        report.checkpoint_id = checkpoint.id
        report.add("checkpoint", "ok", checkpoint.describe())

        applied = apply_prepared(
            prepared,
            self.context,
            grant=ApprovalGrant(plan_digest(prepared), "apply"),
            checkpoint=checkpoints,
            checkpoint_id=checkpoint.id,
        )
        if not applied.ok:
            report.status = "failed"
            report.outcome = "execution_error"
            report.error = "; ".join(applied.errors) or "nothing was applied"
            report.add("apply", "fail", applied.as_text())
            return
        report.add("apply", "ok", applied.as_text())

        quality = self._verify(report, applied.applied + applied.created)
        repair_rounds = 0
        last_signature = (
            failure_signature(self._failure_text(quality))
            if quality.failed
            else ""
        )

        while not quality.verified and repair_rounds < self.max_repairs:
            failure_text = self._failure_text(quality)
            signature = failure_signature(failure_text)
            if signature and signature == last_signature and repair_rounds > 0:
                report.add("repair", "skipped", "same failure repeated; stopping")
                break
            last_signature = signature
            repair_rounds += 1
            report.retries += 1
            repaired = self._repair(
                report,
                failure_text,
                checkpoint=checkpoints,
                checkpoint_id=checkpoint.id,
            )
            if repaired is None:
                break
            quality = self._verify(report, repaired, label=f"re-verify {repair_rounds}")
            if quality.verified:
                report.add("repair", "ok", f"fixed after {repair_rounds} round(s)")
        if not quality.verified and repair_rounds >= self.max_repairs:
            report.add("repair", "skipped", f"no repair rounds left ({self.max_repairs})")

        migrations_ok = self._migrations(report) if quality.verified else True
        report.checks = [check.to_dict() for check in quality.checks]
        verified = quality.verified and migrations_ok
        report.verified = verified
        report.status = "done" if verified else "failed"
        report.outcome = "completed" if verified else "verification_failed"
        report.ok = verified
        if not verified and not self.keep_failed:
            self._rollback_failed(report, checkpoints, checkpoint.id)
        report.answer = self._answer(report, quality)
        report.diff = self._final_diff(report)
        report.add("final-diff", "ok", f"{len(report.diff.splitlines())} diff lines")

    # --- steps ------------------------------------------------------------
    def _understand(self, report: WorkflowReport) -> tuple[ProjectProfile, str, str]:
        started = time.perf_counter()
        profile = scan_project(self.context.project_root, include_tree=False)
        report.add(
            "understand",
            "ok",
            f"{profile.summary_line()}",
            time.perf_counter() - started,
        )

        started = time.perf_counter()
        builder = ContextBuilder(
            self.retriever,
            self.context.project_root,
            budget_tokens=self.settings.context_budget_tokens,
        )
        bundle = builder.build(report.task)
        self._bundle = bundle
        report.context = bundle.to_dict()
        self._emit("context", bundle.to_dict())
        if bundle.items:
            report.add(
                "retrieve",
                "ok",
                f"{len(bundle.items)} chunks from {len(bundle.files)} file(s), "
                f"{bundle.tokens} tokens, {bundle.dropped} dropped",
                time.perf_counter() - started,
            )
        else:
            report.add(
                "retrieve",
                "skipped",
                "no project context found (index empty or unrelated task)",
                time.perf_counter() - started,
            )

        started = time.perf_counter()
        dependencies = self._dependency_summary(bundle)
        report.add(
            "dependencies",
            "ok" if dependencies else "skipped",
            dependencies or "no local import edges for the selected files",
            time.perf_counter() - started,
        )
        return profile, bundle.text(), dependencies

    def _diagnose(self, report: WorkflowReport, task: str) -> str:
        """Run the project's tests *before* editing and feed real failures in.

        A failed test output is the single most useful context for a repair task,
        and a 0.5B model cannot guess it.  Nothing is reported as passing here:
        the check is skipped honestly when not approved or when there are no tests.
        """
        if not self.settings.workflow_pretest:
            return ""
        hinted = bool(_TEST_HINTS.search(task))
        root = self.context.project_root
        command = detect_test_command(root)
        if command is None:
            report.add("diagnose", "skipped", "no test command detected")
            return ""
        started = time.perf_counter()
        try:
            self.context.policy.require(
                Permission.EXEC,
                "run existing tests before editing",
                command=" ".join(command),
            )
        except ApprovalDenied as exc:
            report.add("diagnose", "skipped", f"not approved: {exc}")
            return ""
        result = run_tests(root, command, timeout=min(self.settings.check_timeout, 180))
        first = (result.detail.splitlines() or [result.status])[0][:160]
        if result.status == "pass":
            report.add("diagnose", "ok", first, time.perf_counter() - started)
            return ""
        if result.status == "fail":
            if not hinted:
                # A baseline failure unrelated to a bug-fix task is recorded but
                # not fed in, so it cannot steer an unrelated edit.
                report.add(
                    "diagnose",
                    "fail",
                    f"baseline tests fail (not a bug-fix task): {first}",
                    time.perf_counter() - started,
                )
                return ""
            report.add(
                "diagnose",
                "fail",
                f"existing tests fail (real run, fed to the model): {first}",
                time.perf_counter() - started,
            )
            return (
                "Current test failures (real run before editing):\n"
                + result.detail[:2000]
            )
        report.add("diagnose", "skipped", first, time.perf_counter() - started)
        return ""

    def _expand_context(
        self,
        report: WorkflowReport,
        task: str,
        plan: str,
        *,
        extra: list[str] | None = None,
    ) -> str:
        """Show the target file(s) in full, with line numbers.

        Retrieval returns small chunks; a ``replace_lines`` edit needs the real
        numbering of the whole file.  Only files the task/plan names (or defines a
        named symbol in) are added, and the expansion has its own token budget.
        """
        started = time.perf_counter()
        targets = self._target_files(task, plan, extra=extra)
        # Editing an app's urls.py only makes sense next to the root URLconf that
        # includes it (the "api/" prefix lives there).
        if any(rel.endswith("urls.py") for rel in targets):
            profile = self._django_profile()
            package = (
                profile.settings_module.rsplit(".", 1)[0]
                if profile.settings_module
                else ""
            )
            root_urls = f"{package.replace('.', '/')}/urls.py" if package else ""
            if (
                root_urls
                and root_urls not in targets
                and (self.context.project_root / root_urls).is_file()
            ):
                targets.append(root_urls)
        if not targets:
            report.add("expand-context", "skipped", "no target file identified")
            return ""
        budget = self.settings.workflow_expand_tokens
        parts: list[str] = []
        included: list[str] = []
        used = 0
        for rel in targets[:3]:
            try:
                text = (self.context.project_root / rel).read_text(
                    encoding="utf-8", errors="replace"
                )
            except OSError:
                continue
            block = numbered_file(rel, text)
            if used + estimate_tokens(block) > budget:
                block = truncate_to_tokens(block, max(200, budget - used))
            cost = estimate_tokens(block)
            if cost <= 0:
                continue
            parts.append(block)
            included.append(rel)
            used += cost
        if not parts:
            report.add("expand-context", "skipped", "target files were empty")
            return ""
        report.context["expanded_files"] = included
        report.add(
            "expand-context",
            "ok",
            f"{', '.join(included)} with line numbers, {used} tokens",
            time.perf_counter() - started,
        )
        return "\n\n".join(parts)

    def _target_files(
        self, task: str, plan: str, *, extra: list[str] | None = None
    ) -> list[str]:
        text = f"{task}\n{plan}"
        root = self.context.project_root
        found: list[str] = []
        for raw in extra or []:
            if raw not in found and (root / raw).is_file():
                found.append(raw)
        for raw in _FILE_MENTION.findall(text):
            rel = raw.lstrip("./")
            if rel not in found and (root / rel).is_file():
                found.append(rel)
        if found:
            return found

        identifiers = set(_IDENTIFIER.findall(text))
        if identifiers:
            scanned = 0
            for path in root.rglob("*.py"):
                if any(part in _SKIP_DIRS for part in path.parts):
                    continue
                scanned += 1
                if scanned > 400:
                    break
                try:
                    source = path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                names = module_level_names(source) or set()
                if identifiers & names:
                    rel = path.relative_to(root).as_posix()
                    if rel not in found:
                        found.append(rel)
                if len(found) >= 2:
                    break
        if found:
            return found
        bundle = self._bundle
        return bundle.files[:2] if bundle is not None else []

    def _select_test_target(
        self, report: WorkflowReport, task: str, plan: str
    ) -> TestTarget | None:
        """Choose the one test file a new test belongs in, before proposing edits."""
        if not _TEST_WRITE_HINTS.search(task):
            return None
        started = time.perf_counter()
        modules = [rel for rel in self._target_files(task, plan) if rel.endswith(".py")]
        module = next((rel for rel in modules if "test" not in rel), modules[0] if modules else "")
        if not module:
            report.add("test-target", "skipped", "no module identified for the new test")
            return None
        target = choose_test_target(self.context.project_root, module)
        self._test_target = target
        report.context["test_target"] = target.to_dict()
        report.add(
            "test-target",
            "ok",
            target.describe(),
            time.perf_counter() - started,
        )
        return target

    def _resolve_targets(
        self,
        report: WorkflowReport,
        task: str,
        plan: str,
        test_target: TestTarget | None,
    ) -> TargetDecision:
        """Decide, deterministically, which files this task may change."""
        started = time.perf_counter()
        bundle = self._bundle
        # Only the task decides the allowed files.  The model's own plan often
        # names a file it merely read ("import Product from shop/models.py"), and
        # using it would let the plan widen its own target set.
        decision = resolve_targets(
            self.context.project_root,
            task=task,
            retrieved=bundle.files if bundle is not None else [],
            test_target=test_target,
            writing_tests=bool(_TEST_WRITE_HINTS.search(task)),
        )
        report.context["targets"] = decision.to_dict()
        status = "ok" if decision.confident else "skipped"
        detail = (
            decision.describe()
            if decision.confident
            else "no confident target file; the model's paths are validated but not pinned"
        )
        report.add("targets", status, detail, time.perf_counter() - started)
        return decision

    def _rollback_failed(
        self,
        report: WorkflowReport,
        checkpoints: CheckpointManager,
        checkpoint_id: str,
    ) -> None:
        """Keep changes only when verification succeeded (spec: opt-out exists)."""
        started = time.perf_counter()
        if not checkpoint_id or not report.files_changed:
            return
        try:
            outcome = checkpoints.rollback(checkpoint_id)
        except Exception as exc:  # rollback is a safety net, never a crash source
            report.add("rollback", "fail", f"could not restore the checkpoint: {exc}")
            return
        undone = {*outcome.restored, *outcome.deleted}
        if not undone:
            reason = "; ".join(f"{path}: {why}" for path, why in outcome.skipped[:3])
            report.add("rollback", "fail", reason or "nothing could be restored")
            return
        report.files_changed = [rel for rel in report.files_changed if rel not in undone]
        report.context["rolled_back"] = sorted(undone)
        report.error = (
            (report.error + "\n" if report.error else "")
            + "verification failed, so the changes were rolled back"
        )
        report.add(
            "rollback",
            "ok",
            "restored " + ", ".join(sorted(undone)),
            time.perf_counter() - started,
        )

    def _test_file_lines(self, target: TestTarget) -> int | None:
        path = self.context.project_root / target.path
        if not path.is_file():
            return None
        try:
            return len(path.read_text(encoding="utf-8", errors="replace").splitlines())
        except OSError:
            return None

    def _test_file_text(self, target: TestTarget, *, per_file: int = 900) -> str:
        path = self.context.project_root / target.path
        if not path.is_file():
            return ""
        try:
            return truncate_to_tokens(
                path.read_text(encoding="utf-8", errors="replace"), per_file
            )
        except OSError:
            return ""

    def _django_profile(self) -> DjangoProfile:
        if self._django is None:
            try:
                self._django = detect_django(self.context.project_root)
            except Exception as exc:  # profiling is an extra, never a requirement
                logger.debug("django profile unavailable: %s", exc)
                self._django = DjangoProfile(root=str(self.context.project_root))
        return self._django

    def _run_targeted_tests(self, report: WorkflowReport, quality: QualityReport) -> None:
        """Run just the test file the task was aimed at (then the full suite runs)."""
        target = self._test_target
        if target is None:
            return
        if not (self.context.project_root / target.path).is_file():
            return
        command = targeted_test_command(self.context.project_root, target)
        if command is None:
            return
        started = time.perf_counter()
        try:
            self.context.policy.require(
                Permission.EXEC,
                f"run tests in {target.path}",
                command=" ".join(command),
            )
        except ApprovalDenied as exc:
            report.add("targeted-tests", "skipped", f"not approved: {exc}")
            return
        result = run_tests(
            self.context.project_root, command, timeout=min(self.settings.check_timeout, 300)
        )
        result.name = "tests-targeted"
        quality.checks.append(result)
        report.add(
            "targeted-tests",
            "ok" if result.status != "fail" else "fail",
            f"{target.path}: " + (result.detail.splitlines() or [result.status])[0][:160],
            time.perf_counter() - started,
        )

    def _migration_fallback(self, report: WorkflowReport) -> None:
        """Migration-only tasks: no code edit is needed, only the migration.

        Without this, "create the migration" ends as ``no-edits`` because the
        model has nothing to change, even though Django knows a migration is
        missing.  Success is still proven by Django, never claimed.
        """
        if not re.search(r"\b(migrations?|makemigrations)\b", report.task, re.IGNORECASE):
            return
        profile = self._django_profile()
        if not profile.is_django:
            return
        pending = check_migrations(self.context.project_root)
        if not pending.pending:
            # Nothing would be created, so keep the honest "no edit" report.
            return
        report.add(
            "migration-fallback",
            "ok",
            "migration-only task: no code edit is required",
        )
        self._migrations(report, all_pending=True)
        created = next(
            (
                step
                for step in reversed(report.steps)
                if step.name == "migration-create" and step.status == "ok"
            ),
            None,
        )
        if created is None:
            report.status = "failed"
            report.ok = False
            report.error = "no code edit and no migration was created"
            return
        report.status = "done"
        report.outcome = "completed"
        report.ok = True
        report.verified = True
        report.error = ""
        report.answer = (
            "The model produced no code edit (the task was migration-only).\n"
            f"Migration created and validated: {created.detail}."
        )

    def _migrations(
        self, report: WorkflowReport, *, all_pending: bool = False
    ) -> bool:
        """Check, propose (with approval) and validate Django migrations.

        Only when the change touched a model module, or when ``all_pending`` is
        set for a migration-only task.  ``migrate`` is never run: applying schema
        changes is the developer's deployment decision.
        """
        profile = self._django_profile()
        if not profile.is_django:
            return True
        apps = apps_for_files(profile, report.files_changed)
        if not apps and not all_pending:
            return True
        # ``makemigrations`` opens the configured database for its history check,
        # so it is only run when the database is provably local.
        safe_database, note = test_database_is_safe(profile)
        if not safe_database:
            report.add("migrations", "skipped", note)
            return True
        started = time.perf_counter()
        status = check_migrations(self.context.project_root, apps=apps or None)
        if status.pending and not apps:
            apps = apps_from_output(status.detail)
        if status.pending and not apps:
            report.add("migrations", "skipped", "no local app has a pending migration")
            return True
        if status.status == "clean":
            report.add(
                "migrations", "ok", "no model changes pending", time.perf_counter() - started
            )
            return True
        if status.status != "pending":
            report.add(
                "migrations",
                "skipped",
                f"cannot check migrations ({status.status}): {status.detail[:200]}",
            )
            return True

        last_line = (status.detail.splitlines() or [status.detail])[-1][:200]
        try:
            proposal = propose_migrations(self.context.project_root, apps=apps)
        except MigrationError as exc:
            report.add("migrations", "fail", f"cannot propose a migration: {exc}")
            return False
        self.printer("\nProposed Django migration:\n" + proposal)
        self._emit("migration-proposal", {"apps": apps, "proposal": proposal})
        try:
            self.context.policy.require(
                Permission.WRITE,
                f"create the Django migration for {', '.join(apps)}",
                detail=proposal[:4000],
            )
        except ApprovalDenied as exc:
            report.add("migrations", "fail", f"migration not approved: {exc}")
            return False

        try:
            created, output = create_migrations(
                self.context.project_root, apps=apps, profile=profile
            )
        except MigrationError as exc:
            report.add("migrations", "fail", str(exc))
            return False
        if not created:
            report.add(
                "migrations", "fail", output[-300:] or "no migration file was written"
            )
            return False
        report.add("migration-create", "ok", ", ".join(created))

        ok, problems, inspected = validate_migrations(
            self.context.project_root, created, profile=profile
        )
        for item in inspected:
            report.add("migration-inspect", "ok", item.describe())
        if not ok:
            report.add("migration-validate", "fail", "; ".join(problems[:3])[:800])
            report.add("migrations", "fail", "the generated migration did not validate")
            return False
        report.add(
            "migration-validate",
            "ok",
            "dependencies resolve, makemigrations --check is clean, manage.py check passed",
        )
        report.add(
            "migrations",
            "ok",
            f"created and validated {', '.join(created)} ({last_line[:120]})",
        )
        report.files_changed = sorted({*report.files_changed, *created})
        return True

    def _graph_data(self) -> ImportGraph | None:
        if self._graph is None:
            try:
                self._graph = build_import_graph(self.context.project_root)
            except Exception as exc:  # graph is an optimisation, not a requirement
                logger.debug("import graph unavailable: %s", exc)
                return None
        return self._graph

    def _dependency_summary(self, bundle: ContextBundle) -> str:
        graph = self._graph_data()
        if graph is None or not bundle.files:
            return ""
        lines: list[str] = []
        for rel in bundle.files[:6]:
            deps = graph.dependencies(rel)
            dependents = graph.dependents(rel)
            if deps or dependents:
                lines.append(
                    f"{rel}: imports {', '.join(deps[:4]) or '-'}; "
                    f"used by {', '.join(dependents[:4]) or '-'}"
                )
        return "\n".join(lines)

    def _plan(
        self,
        report: WorkflowReport,
        profile: ProjectProfile,
        context_text: str,
        dependencies: str,
    ) -> str:
        started = time.perf_counter()
        memory = self._memory_text()
        prompt = PLAN_PROMPT.format(
            task=report.task,
            summary=profile.summary_line(),
            memory=memory,
            context=untrusted_context(truncate_to_tokens(context_text, 1000)),
        )
        result = self._chat(
            [
                ChatMessage("system", CHAT_SYSTEM),
                ChatMessage("user", prompt),
            ],
            max_tokens=220,
        )
        plan = result.text.strip() if result is not None else ""
        report.plan = plan
        report.add(
            "plan",
            "ok" if plan else "skipped",
            plan or "model produced no plan; proceeding with the edit request",
            time.perf_counter() - started,
        )
        return plan

    def _propose(
        self,
        report: WorkflowReport,
        plan: str,
        context_text: str,
        dependencies: str,
        *,
        test_target: TestTarget | None = None,
        targets: TargetDecision | None = None,
    ) -> tuple[list | None, list[str]]:
        started = time.perf_counter()
        schema = schema_for(ImplementationPlan)
        attempts = max(1, self.settings.workflow_plan_attempts)
        problems: list[str] = []
        parsed_any = False
        last_reply = ""
        # The examples in the prompt use this path, so a model that copies the
        # example still targets the file the task resolved to.
        target_path = (
            targets.primary
            if targets is not None and targets.confident
            else ("the file named in the task")
        )

        wrapped_context = (
            untrusted_context(context_text) if context_text else "(no code retrieved)"
        )
        for attempt in range(1, attempts + 1):
            if attempt == 1:
                prompt = EDIT_PROMPT.format(
                    task=report.task,
                    summary=report.steps[0].detail if report.steps else "",
                    memory=self._memory_text(),
                    dependencies=dependencies or "(none)",
                    context=wrapped_context,
                    plan=plan or "(no plan)",
                    test_target=(
                        test_target.describe() if test_target else "(not a test-writing task)"
                    ),
                    target_path=target_path,
                )
            else:
                reported = "\n".join(f"- {problem[:300]}" for problem in problems[:6])
                prompt = EDIT_RETRY_PROMPT.format(
                    task=report.task,
                    problems=reported or "- the reply was not a valid edit plan",
                    context=wrapped_context,
                    test_target=(
                        test_target.describe() if test_target else "(not a test-writing task)"
                    ),
                    target_path=target_path,
                )
            # ``fmt`` constrains the decoder to the plan schema: a truncated or
            # non-JSON reply cannot happen when the backend honours it.
            result = self._chat(
                [
                    ChatMessage("system", CHAT_SYSTEM),
                    ChatMessage("user", prompt),
                ],
                max_tokens=self.settings.workflow_edit_tokens,
                fmt=schema,
            )
            if result is None:
                report.status = "error"
                report.error = "model call failed while proposing edits"
                report.add("propose", "fail", report.error)
                return None, problems

            last_reply = result.text.strip()
            if str(result.extra.get("done_reason", "")) == "length":
                # The decoder hit the generation cap mid-JSON; asking again with a
                # concrete, smaller target is the only honest fix for a 0.5B model.
                problems = [
                    "the reply was cut off at the token limit; use ONE edit and keep "
                    "`new` short (at most 15 lines), nothing else"
                ]
                report.add(
                    "propose", "fail", f"attempt {attempt}: reply cut off at the token limit"
                )
                continue
            try:
                edit_plan = plan_from_payload(extract_json(result.text))
                parsed_any = True
            except Exception as exc:  # StructuredOutputError, ValidationError, ValueError
                problems = [f"the reply is not a valid edit plan: {_one_line(exc)}"]
                report.add("propose", "fail", f"attempt {attempt}: {problems[0]}")
                continue

            prepared, problems = prepare_plan(edit_plan, self.context, targets=targets)
            for problem in problems:
                report.add("validate-edit", "fail", problem)
            if prepared:
                report.add(
                    "propose",
                    "ok",
                    f"{len(prepared)} edit(s) validated on attempt {attempt} "
                    f"({len(problems)} rejected) in {time.perf_counter() - started:.1f}s",
                )
                return prepared, problems
            report.add(
                "propose",
                "fail",
                f"attempt {attempt}: no edit passed validation ({len(problems)} problem(s))",
            )

        report.status = "no-edits"
        report.outcome = "no_changes"
        reasons = "\n".join(f"- {problem}" for problem in problems[:5])
        if parsed_any:
            report.error = "no edit passed validation; nothing was written"
        else:
            report.error = (
                "The model did not return a JSON edit plan, so nothing was changed."
                f"\nModel reply: {last_reply[:600]}"
            )
        if reasons:
            report.error += "\n" + reasons
        report.add("propose", "fail", f"gave up after {attempts} attempt(s)")
        return None, problems

    def _repair(
        self,
        report: WorkflowReport,
        failures: str,
        *,
        checkpoint: CheckpointManager,
        checkpoint_id: str,
    ) -> list[str] | None:
        started = time.perf_counter()
        current = self._current_sources(report.files_changed)
        prompt = REPAIR_PROMPT.format(
            task=report.task,
            failures=truncate_to_tokens(failures, 1200),
            context=untrusted_context(current, source="files changed by this task"),
        )
        result = self._chat(
            [
                ChatMessage("system", CHAT_SYSTEM),
                ChatMessage("user", prompt),
            ],
            max_tokens=800,
            fmt=schema_for(ImplementationPlan),
        )
        if result is None:
            report.add("repair", "fail", "model call failed")
            return None
        try:
            edit_plan = plan_from_payload(extract_json(result.text))
        except Exception as exc:
            report.add(
                "repair",
                "fail",
                f"model did not return a valid repair plan: {_one_line(exc)}",
            )
            return None

        allowed = TargetDecision(
            files=[
                rel
                for rel in report.files_changed
                if (self.context.project_root / rel).is_file()
            ],
            confident=bool(report.files_changed),
            reasons=["files changed by this task"],
        )
        prepared, problems = prepare_plan(edit_plan, self.context, targets=allowed)
        if not prepared:
            report.add(
                "repair",
                "fail",
                "repair edits failed validation: " + "; ".join(problems[:3]),
            )
            return None

        diff = plan_diff(prepared)
        self.printer("\nRepair " + "=" * 40 + "\n" + diff)
        try:
            self.context.policy.require(Permission.WRITE, "apply repair edits", detail=diff[:4000])
        except ApprovalDenied as exc:
            report.add("repair", "fail", f"repair not approved: {exc}")
            return None

        applied = apply_prepared(
            prepared,
            self.context,
            grant=ApprovalGrant(plan_digest(prepared), "repair"),
            checkpoint=checkpoint,
            checkpoint_id=checkpoint_id,
        )
        if not applied.ok:
            report.add("repair", "fail", applied.as_text())
            return None
        report.files_changed = sorted({*report.files_changed, *applied.applied, *applied.created})
        report.add(
            "repair",
            "ok",
            f"applied {len(applied.applied) + len(applied.created)} edit(s) "
            f"in {time.perf_counter() - started:.1f}s",
        )
        return applied.applied + applied.created

    def _verify(
        self, report: WorkflowReport, files: list[str], *, label: str = "verify"
    ) -> QualityReport:
        started = time.perf_counter()

        def gate(action: str, command: str) -> None:
            self.context.policy.require(Permission.EXEC, action, command=command)

        # Never run a Django test suite against a database we cannot prove is local.
        safe, database_note = True, ""
        profile = self._django_profile()
        if profile.is_django:
            safe, database_note = test_database_is_safe(profile)

        try:
            quality = run_quality(
                self.context.project_root,
                files=files,
                include_tests=safe,
                include_django=safe,
                timeout=self.settings.check_timeout,
                gate=gate,
            )
        except ApprovalDenied as exc:
            report.add(label, "skipped", f"checks need approval: {exc}")
            return QualityReport(root=str(self.context.project_root))
        except Exception as exc:
            report.add(label, "fail", f"checks crashed: {exc}")
            return QualityReport(root=str(self.context.project_root))

        if not safe:
            report.add(label, "skipped", database_note)
        elif safe:
            self._run_targeted_tests(report, quality)

        report.checks = [check.to_dict() for check in quality.checks]
        report.add(
            label,
            "ok" if quality.ok else "fail",
            quality.summary() + " | " + "; ".join(check.line() for check in quality.checks),
            time.perf_counter() - started,
        )
        return quality

    # --- helpers ----------------------------------------------------------
    def _chat(
        self,
        messages: list[ChatMessage],
        *,
        max_tokens: int,
        fmt: dict[str, Any] | None = None,
    ) -> GenerationResult | None:
        try:
            result = self.provider.chat(
                messages, model=self.model, options={"num_predict": max_tokens}, fmt=fmt
            )
        except DevAIError as exc:
            logger.warning("model call failed: %s", exc)
            return None
        self._prompt_tokens += result.prompt_tokens
        self._completion_tokens += result.completion_tokens
        return result

    def _memory_text(self) -> str:
        if self.memory is None:
            return ""
        try:
            return self.memory.project.as_prompt(str(self.context.project_root), max_tokens=200)
        except Exception:
            return ""

    def _current_sources(self, files: list[str], *, per_file: int = 3500) -> str:
        parts: list[str] = []
        for rel in files[:4]:
            path = self.context.project_root / rel
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            parts.append(f"--- {rel} ---\n{truncate_to_tokens(text, per_file)}")
        return "\n\n".join(parts) or "(no files changed yet)"

    def _failure_text(self, quality: QualityReport) -> str:
        parts = []
        for check in quality.failed:
            parts.append(f"{check.name}:\n{check.detail}")
        return "\n\n".join(parts)[:4000]

    def _answer(self, report: WorkflowReport, quality: QualityReport) -> str:
        changed = ", ".join(report.files_changed) or "no files"
        verdict = "checks passed" if quality.ok else "checks still failing"
        targets = report.context.get("targets") or {}
        lines = []
        if targets.get("primary"):
            lines.append(f"Target file: {targets['primary']}.")
        lines += [
            f"Changed: {changed}.",
            f"Verification: {quality.summary()} ({verdict}).",
        ]
        if report.context.get("rolled_back"):
            lines.append(
                "The changes were rolled back because verification failed; "
                "nothing from this run remains on disk."
            )
        if not quality.verified and not quality.failed:
            lines.append(
                "Verification did not run (the checks were skipped or not approved), "
                "so this change is unverified."
            )
        failed = quality.failed
        if failed:
            lines.append(
                "Failing: "
                + "; ".join(
                    f"{check.name} ({check.detail.splitlines()[0][:100]})" for check in failed
                )
            )
        migration_step = next(
            (step for step in reversed(report.steps) if step.name == "migration-create"),
            None,
        )
        if migration_step is not None:
            lines.append(f"Django migration: {migration_step.status} — {migration_step.detail}")
        if report.checkpoint_id:
            lines.append(f"Rollback: devai checkpoint rollback {report.checkpoint_id}")
        return "\n".join(lines)

    def _final_diff(self, report: WorkflowReport) -> str:
        repo = GitRepo.discover(self.context.project_root)
        if repo is not None:
            try:
                diff = repo.diff(max_chars=12_000)
                if diff.strip():
                    return diff
            except Exception as exc:
                logger.debug("git diff failed: %s", exc)
        if report.diff:
            return report.diff
        return "(no diff available)"

    def _emit(self, kind: str, payload: dict[str, Any]) -> None:
        if self.on_event is None:
            return
        try:
            self.on_event(kind, payload)
        except Exception:  # pragma: no cover - UI callbacks must not break logic
            logger.debug("event callback failed", exc_info=True)


def summarize_report(report: WorkflowReport) -> str:
    """One-screen report for the CLI."""
    lines = [report.as_text(), ""]
    if report.plan:
        lines += ["plan:", report.plan, ""]
    if report.checks:
        lines.append("checks:")
        for check in report.checks:
            lines.append(
                f"  [{check['status']}] {check['name']}: {check['detail'].splitlines()[0][:140]}"
            )
        lines.append("")
    if report.diff:
        lines += ["diff:", report.diff[:6000]]
    if report.answer:
        lines += ["", report.answer]
    return "\n".join(lines)
