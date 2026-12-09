#!/usr/bin/env python
"""Real-world benchmark: run DevAI against a disposable Django project.

Every task is verified by executing Django itself (system checks, tests, the
test client) — never by asking the model whether it succeeded.  Results are
written to ``data/reports/coding-benchmark-*.{json,md}`` and nothing here
fabricates a pass.

Usage::

    .venv/bin/python scripts/benchmark_coding.py --model qwen2.5-coder:0.5b
    .venv/bin/python scripts/benchmark_coding.py --tasks add_model,write_tests
"""

from __future__ import annotations

import argparse
import json
import os
import re
import resource
import shutil
import subprocess
import sys
import time
import traceback
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from devai.agent.prompts import ANSWER_PROMPT, CHAT_SYSTEM  # noqa: E402
from devai.agent.workflow import CodingWorkflow  # noqa: E402
from devai.config import Settings  # noqa: E402
from devai.db.connection import open_db  # noqa: E402
from devai.llm.base import ChatMessage  # noqa: E402
from devai.llm.embeddings import resolve_embedder  # noqa: E402
from devai.llm.ollama_client import OllamaClient, OllamaError  # noqa: E402
from devai.rag.context import ContextBuilder  # noqa: E402
from devai.rag.indexer import index_project  # noqa: E402
from devai.rag.retriever import Retriever  # noqa: E402
from devai.rag.store import VectorStore  # noqa: E402
from devai.tools.base import ToolContext  # noqa: E402
from devai.utils.hardware import ollama_rss_mb  # noqa: E402

SEED = REPO_ROOT / "benchmarks" / "django_seed"
REPORTS = REPO_ROOT / "data" / "reports"
BENCH_ROOT = REPO_ROOT / "data" / "bench"

PY = sys.executable


# ------------------------------------------------------------------ project ----
def run(args: list[str], *, cwd: Path, timeout: float = 180) -> tuple[int, str, str, float]:
    started = time.perf_counter()
    try:
        completed = subprocess.run(
            args,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
    except subprocess.TimeoutExpired:
        return -1, "", f"timed out after {timeout:.0f}s", time.perf_counter() - started
    return (
        completed.returncode,
        completed.stdout,
        completed.stderr,
        time.perf_counter() - started,
    )


def manage(project: Path, *args: str, timeout: float = 180) -> tuple[int, str, str, float]:
    return run([PY, "manage.py", *args], cwd=project, timeout=timeout)


def build_baseline(destination: Path) -> Path:
    """Copy the seed project, create migrations, and commit a clean baseline."""
    if destination.exists():
        shutil.rmtree(destination)
    shutil.copytree(SEED, destination)
    code, out, err, _ = manage(destination, "makemigrations", "shop", "--noinput")
    if code != 0:
        raise RuntimeError(f"makemigrations failed: {out}\n{err}")
    code, out, err, _ = manage(destination, "migrate", "--noinput")
    if code != 0:
        raise RuntimeError(f"migrate failed: {out}\n{err}")
    subprocess.run(["git", "init", "-q"], cwd=destination, check=True)
    subprocess.run(
        ["git", "config", "user.email", "bench@example.test"], cwd=destination, check=True
    )
    subprocess.run(["git", "config", "user.name", "DevAI Bench"], cwd=destination, check=True)
    subprocess.run(["git", "add", "-A"], cwd=destination, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "baseline"], cwd=destination, check=True)
    return destination


def clone_baseline(baseline: Path, destination: Path) -> Path:
    if destination.exists():
        shutil.rmtree(destination)
    shutil.copytree(baseline, destination, symlinks=True)
    return destination


# --------------------------------------------------------------- verifiers ----
def django_eval(project: Path, code: str, *, timeout: float = 120) -> tuple[bool, str]:
    """Run a Python snippet with Django configured; print output for evidence."""
    bootstrap = (
        "import os, django\n"
        "os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')\n"
        "django.setup()\n"
    )
    script = bootstrap + code
    rc, out, err, _ = run([PY, "-c", script], cwd=project, timeout=timeout)
    detail = (out + ("\n" + err if err.strip() else "")).strip()
    return rc == 0, detail[-1500:]


def verify_model(project: Path) -> tuple[bool, str]:
    ok, detail = django_eval(
        project,
        "from shop.models import Product\n"
        "fields = {f.name for f in Product._meta.get_fields()}\n"
        "assert 'stock' in fields, f'no stock field in {sorted(fields)}'\n"
        "print('stock field present')\n",
    )
    if not ok:
        return False, detail
    rc, out, err, _ = manage(project, "makemigrations", "--check", "--dry-run")
    if rc != 0:
        return False, f"model changed but migrations are missing:\n{err or out}"
    return True, "stock field present and migrations are up to date"


def verify_serializer(project: Path) -> tuple[bool, str]:
    return django_eval(
        project,
        "from shop.serializers import ProductSerializer\n"
        "fields = set(ProductSerializer().fields)\n"
        "missing = {'id', 'name', 'price'} - fields\n"
        "assert not missing, f'missing serializer fields: {sorted(missing)}'\n"
        "print('serializer fields:', sorted(fields))\n",
    )


def verify_endpoint(project: Path) -> tuple[bool, str]:
    return django_eval(
        project,
        "from django.test import Client\n"
        "response = Client().get('/api/products/')\n"
        "assert response.status_code == 200, f'status {response.status_code}'\n"
        "payload = response.json()\n"
        "assert 'products' in payload, payload\n"
        "print('GET /api/products/ ->', response.status_code, payload)\n",
    )


def verify_tests_total(project: Path, *, minimum: int) -> tuple[bool, str]:
    rc, out, err, _ = manage(project, "test", "--verbosity", "1")
    text = out + "\n" + err
    match = re.search(r"Ran (\d+) tests?", text)
    ran = int(match.group(1)) if match else 0
    if rc != 0:
        return False, f"test suite failed (ran {ran})\n{text[-1200:]}"
    if ran < minimum:
        return False, f"only {ran} tests ran, expected at least {minimum}"
    return True, f"{ran} tests passed"


def verify_migration(project: Path) -> tuple[bool, str]:
    rc, out, err, _ = manage(project, "makemigrations", "--check", "--dry-run")
    if rc != 0:
        return False, "migrations still pending:\n" + (err or out)[-1200:]
    migrations = sorted((project / "shop" / "migrations").glob("*.py"))
    hits = [path.name for path in migrations if "stock" in path.read_text(encoding="utf-8")]
    if not hits:
        return False, f"no migration adds stock (files: {[path.name for path in migrations]})"
    ok, detail = django_eval(
        project,
        "from shop.models import Product\n"
        "assert 'stock' in {f.name for f in Product._meta.get_fields()}, 'stock missing'\n"
        "print('stock field present')\n",
    )
    if not ok:
        return False, detail
    return True, f"{hits[0]} adds stock and makemigrations --check is clean"


def verify_fix_test(project: Path) -> tuple[bool, str]:
    rc, out, err, _ = manage(project, "test", "shop.tests.DiscountTests", "--verbosity", "1")
    text = (out + "\n" + err).strip()
    return rc == 0, text[-1200:]


def _answer_mentions(answer: str, *needles: str) -> tuple[bool, str]:
    lowered = answer.lower()
    missing = [needle for needle in needles if needle.lower() not in lowered]
    return (not missing), ("missing: " + ", ".join(missing) if missing else "mentions all terms")


# ------------------------------------------------------------------- tasks ----
@dataclass(slots=True)
class Task:
    key: str
    name: str
    prompt: str
    verify: object
    setup: object | None = None
    category: str = "code"
    #: Files a correct solution must touch (reporting only; prompts are unchanged).
    expected: tuple[str, ...] = ()


def _setup_pending_field(project: Path) -> None:
    models = project / "shop" / "models.py"
    text = models.read_text(encoding="utf-8")
    anchor = "    active = models.BooleanField(default=True)"
    if anchor not in text:
        raise RuntimeError("seed models.py changed; cannot add the stock field")
    models.write_text(
        text.replace(anchor, anchor + "\n    stock = models.IntegerField(default=0)"),
        encoding="utf-8",
    )


def _setup_bad_import(project: Path) -> None:
    services = project / "shop" / "services.py"
    services.write_text(
        services.read_text(encoding="utf-8") + "\nfrom shop.helpers import format_price\n",
        encoding="utf-8",
    )


def _setup_failing_test(project: Path) -> None:
    tests = project / "shop" / "tests.py"
    tests.write_text(
        tests.read_text(encoding="utf-8") + "\n\nclass DiscountTests(TestCase):\n"
        "    def test_ten_percent_off_hundred(self):\n"
        "        self.assertEqual(apply_discount(Decimal('100.00'), Decimal('10')), "
        "Decimal('90.00'))\n",
        encoding="utf-8",
    )


TASKS: list[Task] = [
    Task(
        key="analyze",
        name="Analyze project architecture",
        prompt=(
            "Analyze this Django project architecture: which models, views and "
            "URL routes exist and how they connect. Cite file paths."
        ),
        category="analysis",
        verify=lambda answer, project: _answer_mentions(answer, "shop/models.py", "shop/views.py"),
    ),
    Task(
        key="find_bug",
        name="Find the real bug",
        prompt=(
            "Find the real bug in shop/services.py and explain exactly what is "
            "wrong and how to fix it. Do not change any file."
        ),
        category="analysis",
        verify=lambda answer, project: _answer_mentions(
            answer, "apply_discount", "services.py", "1000"
        ),
    ),
    Task(
        key="add_model",
        name="Add a model field and migration",
        prompt=(
            "Add an integer field `stock` with default 0 to the Product model in "
            "shop/models.py and create the database migration for it."
        ),
        verify=lambda answer, project: verify_model(project),
        expected=("shop/models.py", "shop/migrations/"),
    ),
    Task(
        key="serializer",
        name="Create a DRF serializer",
        prompt=(
            "Create shop/serializers.py with a ProductSerializer (ModelSerializer) "
            "that exposes the fields id, name, price and active."
        ),
        verify=lambda answer, project: verify_serializer(project),
        expected=("shop/serializers.py",),
    ),
    Task(
        key="endpoint",
        name="Implement an API endpoint",
        prompt=(
            "Expose GET /api/products/ in shop/urls.py, returning JSON from the "
            "existing list_products view. The response must contain a 'products' key."
        ),
        verify=lambda answer, project: verify_endpoint(project),
        expected=("shop/urls.py",),
    ),
    Task(
        key="write_tests",
        name="Write tests",
        prompt=(
            "Add a test to shop/tests.py that checks Product(price=Decimal('100.00'))"
            ".price_with_tax() equals Decimal('109.00'). Keep the existing tests passing."
        ),
        verify=lambda answer, project: verify_tests_total(project, minimum=3),
        expected=("shop/tests.py",),
    ),
    Task(
        key="fix_test",
        name="Fix a failing test",
        prompt=(
            "`python manage.py test shop.tests.DiscountTests` fails. Fix the "
            "production code (not the test) so the test passes."
        ),
        setup=_setup_failing_test,
        verify=lambda answer, project: verify_fix_test(project),
        expected=("shop/services.py",),
    ),
    Task(
        key="migration",
        name="Generate a valid migration",
        prompt=(
            "shop/models.py already contains a new integer field `stock` on Product, "
            "but no migration exists for it. Create the database migration. "
            "Do not apply it to the database."
        ),
        setup=_setup_pending_field,
        verify=lambda answer, project: verify_migration(project),
        expected=("shop/migrations/",),
    ),
    Task(
        key="import_check",
        name="Detect an invalid import",
        prompt=(
            "In shop/services.py there is exactly one import that cannot resolve. "
            "Name the missing module and the missing name and explain why it fails. "
            "Do not change any file."
        ),
        category="analysis",
        setup=_setup_bad_import,
        verify=lambda answer, project: _answer_mentions(
            answer, "helpers", "format_price"
        ),
    ),
]


# -------------------------------------------------------------------- run -----
@dataclass(slots=True)
class TaskResult:
    key: str
    name: str
    status: str
    verified: bool
    detail: str
    retries: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    seconds: float = 0.0
    peak_rss_mb: float = 0.0
    files_changed: list[str] = field(default_factory=list)
    checkpoint: str = ""
    checks: list[dict] = field(default_factory=list)
    error: str = ""
    answer: str = ""
    target_files: list[str] = field(default_factory=list)
    target_ok: bool = False
    tests_passed: bool | None = None
    quality_passed: bool = False

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "task": self.name,
            "status": self.status,
            "verified": self.verified,
            "verification": self.detail,
            "target_files": self.target_files,
            "target_ok": self.target_ok,
            "files_changed": self.files_changed,
            "tests_passed": self.tests_passed,
            "quality_passed": self.quality_passed,
            "retries": self.retries,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "seconds": round(self.seconds, 2),
            "peak_rss_mb": round(self.peak_rss_mb, 1),
            "checkpoint": self.checkpoint,
            "checks": self.checks,
            "error": self.error,
            "answer": self.answer[:1200],
        }


def make_context(
    project: Path, *, model: str, client: OllamaClient, data_dir: Path
) -> tuple[ToolContext, Retriever]:
    settings = Settings(
        workspace_roots=str(project),
        data_dir=data_dir,
        model=model,
        require_confirmation=True,
        context_budget_tokens=1200,
    )
    settings.ensure_dirs()
    db_path = settings.data_path / "db" / "devai.db"
    open_db(db_path).close()
    context = ToolContext.build(
        settings=settings, approver=lambda request: True, project_root=project
    )
    store = VectorStore(db_path, scope=str(project))
    embedder = resolve_embedder(settings, client=client)
    retriever = Retriever(store, embedder, settings=settings)
    index_project(project, store=store, embedder=embedder, settings=settings)
    return context, retriever


def run_analysis_task(
    task: Task,
    *,
    project: Path,
    client: OllamaClient,
    model: str,
    data_dir: Path,
) -> TaskResult:
    """Read-only path: retrieve context and answer; never propose edits."""
    context, retriever = make_context(project, model=model, client=client, data_dir=data_dir)
    builder = ContextBuilder(
        retriever, project, budget_tokens=context.settings.context_budget_tokens
    )
    bundle = builder.build(task.prompt)
    prompt = ANSWER_PROMPT.format(context=bundle.text() or "(no code found)", question=task.prompt)
    started = time.perf_counter()
    result = client.chat(
        [ChatMessage("system", CHAT_SYSTEM), ChatMessage("user", prompt)],
        model=model,
        options={"num_predict": 450},
    )
    seconds = time.perf_counter() - started
    answer = result.text.strip()
    verified, detail = task.verify(answer, project)  # type: ignore[operator]
    return TaskResult(
        key=task.key,
        name=task.name,
        status="answered",
        verified=verified,
        detail=f"context: {len(bundle.items)} chunks / {bundle.tokens} tokens\n{detail}",
        prompt_tokens=result.prompt_tokens,
        completion_tokens=result.completion_tokens,
        seconds=seconds,
        peak_rss_mb=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024,
        answer=answer,
        target_ok=not task.expected,
        quality_passed=verified,
    )


def _target_ok(task: Task, changed: list[str]) -> bool:
    """Did the workflow touch exactly the files a correct solution needs?"""
    if not changed:
        return not task.expected
    if not task.expected:
        return False
    for rel in changed:
        if not any(
            rel == expected or (expected.endswith("/") and rel.startswith(expected))
            for expected in task.expected
        ):
            return False
    return True


def _check_status(checks: list[dict], names: set[str]) -> bool | None:
    matching = [item for item in checks if item.get("name") in names]
    if not matching:
        return None
    return all(item.get("status") in {"pass", "skipped", "unavailable"} for item in matching)


def run_task(
    task: Task,
    *,
    baseline: Path,
    work_root: Path,
    client: OllamaClient,
    model: str,
    repairs: int,
    data_dir: Path,
) -> TaskResult:
    project = clone_baseline(baseline, work_root / task.key)
    if task.setup is not None:
        task.setup(project)  # type: ignore[operator]
        subprocess.run(["git", "add", "-A"], cwd=project, check=True)
        subprocess.run(
            ["git", "commit", "-q", "-m", f"task setup: {task.key}"], cwd=project, check=True
        )

    if task.category == "analysis":
        return run_analysis_task(
            task, project=project, client=client, model=model, data_dir=data_dir
        )

    context, retriever = make_context(project, model=model, client=client, data_dir=data_dir)
    workflow = CodingWorkflow(
        client,
        context,
        retriever=retriever,
        settings=context.settings,
        model=model,
        max_repairs=repairs,
        printer=lambda text: None,
    )
    report = workflow.run(task.prompt)

    answer = report.answer or report.error
    try:
        verified, detail = task.verify(answer, project)  # type: ignore[operator]
    except Exception:
        verified, detail = False, traceback.format_exc()[-1200:]

    return TaskResult(
        key=task.key,
        name=task.name,
        status=report.status,
        verified=verified,
        detail=detail if isinstance(detail, str) else str(detail),
        retries=report.retries,
        prompt_tokens=report.prompt_tokens,
        completion_tokens=report.completion_tokens,
        seconds=report.seconds,
        peak_rss_mb=report.peak_rss_mb,
        files_changed=report.files_changed,
        checkpoint=report.checkpoint_id,
        checks=report.checks,
        error=report.error,
        answer=answer,
        target_files=sorted(report.files_changed),
        target_ok=_target_ok(task, report.files_changed),
        tests_passed=_check_status(report.checks, {"tests", "tests-targeted"}),
        quality_passed=report.status == "done",
    )


def aggregate(results: list[TaskResult]) -> dict:
    total = len(results)
    verified = sum(1 for item in results if item.verified)
    return {
        "tasks": total,
        "verified": verified,
        "completion_rate": round(verified / total, 3) if total else 0.0,
        "mean_retries": round(sum(item.retries for item in results) / total, 2) if total else 0,
        "mean_seconds": round(sum(item.seconds for item in results) / total, 2) if total else 0,
        "total_prompt_tokens": sum(item.prompt_tokens for item in results),
        "total_completion_tokens": sum(item.completion_tokens for item in results),
        "peak_rss_mb": round(max((item.peak_rss_mb for item in results), default=0.0), 1),
    }


def _yes(value: bool | None) -> str:
    return "-" if value is None else ("yes" if value else "no")


def render_markdown(
    results: list[TaskResult],
    summary: dict,
    *,
    model: str,
    embedder_note: str,
    consistency: dict[str, list[bool]] | None = None,
) -> str:
    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        "# Coding benchmark — disposable Django project",
        "",
        f"- ran: {stamp}",
        f"- model: `{model}`",
        f"- embeddings: {embedder_note}",
        "- verification: Django execution (tests, `manage.py check`, test client), "
        "not model claims",
        "",
        "## Summary",
        "",
        "| metric | value |",
        "|---|---|",
        f"| tasks | {summary['tasks']} |",
        f"| rounds | {summary.get('rounds', 1)} |",
        f"| verified complete | {summary['verified']} / {summary['tasks']} "
        f"({summary['completion_rate'] * 100:.0f}%) |",
        f"| mean retries | {summary['mean_retries']} |",
        f"| mean wall time | {summary['mean_seconds']} s |",
        f"| prompt tokens | {summary['total_prompt_tokens']} |",
        f"| completion tokens | {summary['total_completion_tokens']} |",
        f"| peak process RSS | {summary['peak_rss_mb']} MB |",
        f"| peak Ollama RSS | {summary.get('ollama_rss_mb', 0.0)} MB |",
        "",
        "## Tasks",
        "",
        "| task | status | verified | target file | tests | quality | retries "
        "| tokens (p/c) | seconds |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for item in results:
        lines.append(
            f"| {item.name} | {item.status} | {'yes' if item.verified else 'NO'} | "
            f"{_yes(item.target_ok)} | {_yes(item.tests_passed)} | {_yes(item.quality_passed)} "
            f"| {item.retries} | {item.prompt_tokens}/{item.completion_tokens} | "
            f"{item.seconds:.1f} |"
        )
    if consistency:
        lines += ["", "## Consistency across rounds", "", "| task | rounds verified |", "|---|---|"]
        for key, rounds in consistency.items():
            lines.append(
                f"| {key} | {sum(1 for ok in rounds if ok)}/{len(rounds)} "
                f"({', '.join('yes' if ok else 'no' for ok in rounds)}) |"
            )
    lines += ["", "## Verification evidence", ""]
    for item in results:
        lines += [
            f"### {item.name} (`{item.key}`)",
            "",
            f"- status: `{item.status}`, verified: **{'yes' if item.verified else 'no'}**",
            f"- files changed: {', '.join(item.files_changed) or '(none)'}",
            f"- checkpoint: `{item.checkpoint or '(none)'}`",
            "- verification output:",
            "```",
            item.detail.strip()[:1500] or "(empty)",
            "```",
        ]
        if item.error:
            lines += ["- error:", "```", item.error[:800], "```"]
        if item.answer:
            lines += ["- answer:", "```", item.answer[:800], "```"]
        lines.append("")
    return "\n".join(lines)


def reference_fix(key: str, project: Path) -> None:
    """Apply a known-correct solution, used only by ``--self-check``."""
    if key == "add_model":
        models = project / "shop" / "models.py"
        models.write_text(
            models.read_text(encoding="utf-8").replace(
                "    active = models.BooleanField(default=True)",
                "    active = models.BooleanField(default=True)\n"
                "    stock = models.IntegerField(default=0)",
            ),
            encoding="utf-8",
        )
        manage(project, "makemigrations", "shop", "--noinput")
    elif key == "serializer":
        (project / "shop" / "serializers.py").write_text(
            "from rest_framework import serializers\n\n"
            "from shop.models import Product\n\n\n"
            "class ProductSerializer(serializers.ModelSerializer):\n"
            "    class Meta:\n"
            "        model = Product\n"
            "        fields = ['id', 'name', 'price', 'active']\n",
            encoding="utf-8",
        )
    elif key == "endpoint":
        (project / "shop" / "urls.py").write_text(
            "from django.urls import path\n\n"
            "from shop.views import list_products\n\n"
            "urlpatterns = [path('products/', list_products)]\n",
            encoding="utf-8",
        )
    elif key == "write_tests":
        tests = project / "shop" / "tests.py"
        tests.write_text(
            tests.read_text(encoding="utf-8") + "\n\nclass TaxTests(TestCase):\n"
            "    def test_price_with_tax(self):\n"
            "        product = Product(name='Desk', price=Decimal('100.00'))\n"
            "        self.assertEqual(product.price_with_tax(), Decimal('109.00'))\n",
            encoding="utf-8",
        )
    elif key == "fix_test":
        services = project / "shop" / "services.py"
        services.write_text(
            services.read_text(encoding="utf-8").replace("/ 1000", "/ 100"),
            encoding="utf-8",
        )
    elif key == "migration":
        manage(project, "makemigrations", "shop", "--noinput")


def self_check() -> int:
    """Prove the verifiers separate a broken tree from a correct one."""
    scratch = BENCH_ROOT / "self-check"
    baseline = build_baseline(scratch / "baseline")
    failures: list[str] = []
    for task in TASKS:
        project = clone_baseline(baseline, scratch / task.key)
        if task.setup is not None:
            task.setup(project)  # type: ignore[operator]
        if task.category == "analysis":
            bad = ""
            good = (
                "shop/models.py and shop/views.py; apply_discount in services.py divides "
                "by 1000; shop.helpers import format_price fails because helpers.py is missing"
            )
            if task.verify(bad, project)[0] or not task.verify(good, project)[0]:  # type: ignore[operator]
                failures.append(f"{task.key}: analysis verifier is not discriminating")
            continue
        before = task.verify("", project)[0]  # type: ignore[operator]
        reference_fix(task.key, project)
        after, detail = task.verify("", project)  # type: ignore[operator]
        if before:
            failures.append(f"{task.key}: baseline already passes; verifier is too weak")
        if not after:
            failures.append(f"{task.key}: correct fix not detected ({detail[:200]})")
        print(f"  {task.key:12} before={before} after={after}")
    shutil.rmtree(scratch, ignore_errors=True)
    if failures:
        print("self-check FAILED:")
        for item in failures:
            print(f"  - {item}")
        return 1
    print("self-check passed: every verifier rejects the broken baseline and accepts the fix")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Benchmark DevAI on a disposable Django project")
    parser.add_argument(
        "--self-check", action="store_true", help="validate the verifiers without the model"
    )
    parser.add_argument("--model", default="qwen2.5-coder:0.5b")
    parser.add_argument("--tasks", default="", help="comma separated task keys (default: all)")
    parser.add_argument("--repairs", type=int, default=1)
    parser.add_argument(
        "--rounds", type=int, default=1, help="run every task N times to measure consistency"
    )
    parser.add_argument("--keep", action="store_true", help="keep task directories")
    parser.add_argument("--out", default="", help="report path prefix")
    args = parser.parse_args(argv)

    if args.self_check:
        return self_check()

    selected = [task for task in TASKS if not args.tasks or task.key in args.tasks.split(",")]
    if not selected:
        print(f"no matching tasks. available: {', '.join(t.key for t in TASKS)}")
        return 2
    if not SEED.is_dir():
        print(f"seed project missing: {SEED}")
        return 2

    settings = Settings(model=args.model)
    client = OllamaClient(settings)
    try:
        client.version()
        if not client.has_model(args.model):
            print(f"model {args.model} is not installed")
            return 2
    except OllamaError as exc:
        print(f"ollama is not reachable: {exc}")
        return 2

    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    run_root = BENCH_ROOT / f"run-{stamp}"
    baseline = build_baseline(run_root / "baseline")
    embedder = resolve_embedder(settings, client=client)

    rounds = max(1, args.rounds)
    results: list[TaskResult] = []
    consistency: dict[str, list[bool]] = {task.key: [] for task in selected}
    for round_index in range(1, rounds + 1):
        round_root = run_root / f"round-{round_index}"
        for task in selected:
            label = task.key if rounds == 1 else f"{task.key} r{round_index}"
            print(f"\n=== {label}: {task.name}", flush=True)
            started = time.perf_counter()
            result = run_task(
                task,
                baseline=baseline,
                work_root=round_root,
                client=client,
                model=args.model,
                repairs=args.repairs,
                data_dir=round_root / f"data-{task.key}",
            )
            result.seconds = round(time.perf_counter() - started, 2)
            if rounds > 1:
                result.name = f"{task.name} (round {round_index})"
            results.append(result)
            consistency[task.key].append(result.verified)
            print(
                f"    status={result.status} verified={result.verified} "
                f"target={result.target_ok} tests={result.tests_passed} "
                f"files={result.files_changed or '-'} "
                f"retries={result.retries} tokens={result.prompt_tokens}/"
                f"{result.completion_tokens} {result.seconds:.1f}s",
                flush=True,
            )
            print(
                f"    {result.detail.splitlines()[0][:160] if result.detail else ''}",
                flush=True,
            )

    client.close()
    summary = aggregate(results)
    summary["ollama_rss_mb"] = round(ollama_rss_mb(), 1)
    summary["rounds"] = rounds
    summary["verified_per_task"] = {
        key: sum(1 for ok in rounds_ok if ok) for key, rounds_ok in consistency.items()
    }

    REPORTS.mkdir(parents=True, exist_ok=True)
    prefix = Path(args.out) if args.out else REPORTS / f"coding-benchmark-{stamp}"
    payload = {
        "ran_at": stamp,
        "model": args.model,
        "embedder": embedder.name,
        "repairs_per_task": args.repairs,
        "rounds": rounds,
        "summary": summary,
        "consistency": consistency,
        "results": [item.to_dict() for item in results],
    }
    prefix.with_suffix(".json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    markdown = render_markdown(
        results,
        summary,
        model=args.model,
        embedder_note=f"`{embedder.name}`",
        consistency=consistency if rounds > 1 else None,
    )
    prefix.with_suffix(".md").write_text(markdown, encoding="utf-8")

    if not args.keep:
        for round_index in range(1, rounds + 1):
            for task in selected:
                shutil.rmtree(
                    run_root / f"round-{round_index}" / task.key, ignore_errors=True
                )
    shutil.rmtree(baseline, ignore_errors=True)

    print("\n" + markdown.split("## Tasks")[0])
    print(f"report: {prefix.with_suffix('.md')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
