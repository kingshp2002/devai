"""Django intelligence: profile detection, migrations, test targeting, safety."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from devai.agent.workflow import CodingWorkflow
from devai.config import Settings
from devai.db.connection import open_db
from devai.django_migrations import (
    MigrationError,
    _manage,
    check_migrations,
    create_migrations,
    inspect_migration,
    propose_migrations,
    validate_migrations,
)
from devai.django_migrations import test_database_is_safe as database_is_safe
from devai.llm.base import ChatMessage, GenerationResult
from devai.project.django import DjangoProfile, apps_for_files, detect_django
from devai.testintel import choose_test_target, related_test_files, targeted_test_command
from devai.testintel import test_write_directive as write_directive
from devai.tools.base import ToolContext

MANAGE = """#!/usr/bin/env python
import os
import sys

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

from django.core.management import execute_from_command_line

execute_from_command_line(sys.argv)
"""


def _django_project(tmp_path: Path) -> Path:
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "config" / "settings.py").write_text(
        "from pathlib import Path\n\n"
        "BASE_DIR = Path(__file__).resolve().parent.parent\n\n"
        "SECRET_KEY = 'test-only'\n"
        "DEBUG = True\n"
        "INSTALLED_APPS = ['django.contrib.contenttypes', 'shop']\n"
        "MIDDLEWARE = ['django.middleware.security.SecurityMiddleware']\n"
        "DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3', "
        "'NAME': BASE_DIR / 'db.sqlite3'}}\n"
        "USE_TZ = True\n",
        encoding="utf-8",
    )
    shop = tmp_path / "shop"
    shop.mkdir()
    (shop / "__init__.py").write_text("", encoding="utf-8")
    (shop / "models.py").write_text(
        "from django.db import models\n\n\n"
        "class Product(models.Model):\n"
        "    name = models.CharField(max_length=20)\n",
        encoding="utf-8",
    )
    (shop / "views.py").write_text(
        "from django.http import JsonResponse\n"
        "from rest_framework.permissions import IsAuthenticated\n\n\n"
        "class ProductView:\n"
        "    permission_classes = [IsAuthenticated]\n\n\n"
        "def list_products(request):\n"
        "    return JsonResponse({'products': []})\n",
        encoding="utf-8",
    )
    (shop / "urls.py").write_text(
        "from django.urls import path\n\n"
        "from shop.views import list_products\n\n"
        "urlpatterns = [path('api/products/', list_products)]\n",
        encoding="utf-8",
    )
    (shop / "serializers.py").write_text(
        "from rest_framework import serializers\n\n\n"
        "class ProductSerializer(serializers.ModelSerializer):\n"
        "    class Meta:\n"
        "        model = None\n"
        "        fields = ['id']\n",
        encoding="utf-8",
    )
    (shop / "migrations").mkdir()
    (shop / "migrations" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "manage.py").write_text(MANAGE, encoding="utf-8")
    return tmp_path


# ------------------------------------------------------------------ profile ---
def test_profile_detects_settings_apps_models_urls_and_databases(tmp_path):
    root = _django_project(tmp_path)

    profile = detect_django(root)

    assert profile.is_django
    assert profile.settings_module == "config.settings"
    assert profile.settings_file == "config/settings.py"
    assert profile.databases["default"] == "django.db.backends.sqlite3"
    assert "django.middleware.security.SecurityMiddleware" in profile.middleware
    shop = next(app for app in profile.apps if app.name == "shop")
    assert shop.models == ["Product"]
    assert "list_products" in shop.views and "ProductView" in shop.views
    assert shop.serializers == ["ProductSerializer"]
    assert shop.urls == ["api/products/"]
    assert shop.permissions == ["IsAuthenticated"]
    assert shop.migration_dir == "shop/migrations"
    assert apps_for_files(profile, ["shop/models.py"]) == ["shop"]
    assert apps_for_files(profile, ["shop/views.py"]) == []
    assert "Django project" in profile.summary()


def test_non_django_project_is_reported_honestly(tmp_path):
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    profile = detect_django(tmp_path)
    assert not profile.is_django
    assert profile.summary() == "not a Django project"


# --------------------------------------------------------------- migrations ---
def test_migration_cycle_creates_inspects_and_never_touches_the_database(tmp_path):
    root = _django_project(tmp_path)
    assert check_migrations(root).status == "pending"

    proposal = propose_migrations(root)
    assert "CreateModel" in proposal and "Product" in proposal

    created, _output = create_migrations(root)
    assert created == ["shop/migrations/0001_initial.py"]
    ok, problems, inspected = validate_migrations(root, created)
    assert ok, problems
    assert inspected and inspected[0].operations

    models = root / "shop" / "models.py"
    models.write_text(
        models.read_text(encoding="utf-8") + "    stock = models.IntegerField(default=0)\n",
        encoding="utf-8",
    )
    assert check_migrations(root).status == "pending"
    proposal = propose_migrations(root)
    assert "AddField" in proposal and "stock" in proposal

    created, _output = create_migrations(root)
    assert created == ["shop/migrations/0002_product_stock.py"]
    record = inspect_migration(root / created[0], root=root)
    assert record.app == "shop"
    assert any(op.kind == "AddField" and op.name == "stock" for op in record.operations)
    ok, problems, _ = validate_migrations(root, created)
    assert ok, problems
    assert check_migrations(root).status == "clean"
    # makemigrations may create an empty sqlite file (history check), but it
    # must never apply anything: no django_migrations table may appear.
    database = root / "db.sqlite3"
    if database.exists():
        with sqlite3.connect(database) as connection:
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
        assert "django_migrations" not in tables


def test_migration_module_refuses_to_apply_migrations(tmp_path):
    root = _django_project(tmp_path)
    with pytest.raises(MigrationError):
        _manage(root, "migrate", "--noinput")
    assert not (root / "db.sqlite3").exists()


def test_validate_migrations_reports_a_missing_dependency(tmp_path):
    root = _django_project(tmp_path)
    migrations = root / "shop" / "migrations"
    bad = migrations / "0001_broken.py"
    bad.write_text(
        "from django.db import migrations\n\n"
        "class Migration(migrations.Migration):\n"
        "    dependencies = [('shop', '0000_missing')]\n"
        "    operations = []\n",
        encoding="utf-8",
    )
    ok, problems, inspected = validate_migrations(root, ["shop/migrations/0001_broken.py"])
    assert not ok
    assert inspected and not inspected[0].operations
    assert any("0000_missing" in problem for problem in problems)


def test_test_database_guard_allows_sqlite_and_blocks_servers(tmp_path):
    profile = DjangoProfile(
        root=str(tmp_path), is_django=True, databases={"default": "django.db.backends.sqlite3"}
    )
    assert database_is_safe(profile)[0]

    profile.databases = {"default": "django.db.backends.postgresql"}
    ok, note = database_is_safe(profile)
    assert not ok
    assert "postgresql" in note


# ------------------------------------------------------------ test targeting --
def test_choose_test_target_prefers_the_existing_app_tests_file(tmp_path):
    (tmp_path / "shop").mkdir()
    (tmp_path / "shop" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "shop" / "models.py").write_text("", encoding="utf-8")
    (tmp_path / "shop" / "tests.py").write_text(
        "from django.test import TestCase\n", encoding="utf-8"
    )
    (tmp_path / "manage.py").write_text("# manage\n", encoding="utf-8")

    target = choose_test_target(tmp_path, "shop/models.py")

    assert target.path == "shop/tests.py"
    assert target.exists
    assert target.runner == "django"
    assert target.label == "shop.tests"
    assert target.command()[1:3] == ["manage.py", "test"]
    assert "shop/models.py" not in related_test_files(tmp_path, "shop/models.py")


def test_choose_test_target_follows_the_app_tests_package(tmp_path):
    (tmp_path / "shop" / "tests").mkdir(parents=True)
    (tmp_path / "shop" / "tests" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "shop" / "tests" / "test_views.py").write_text("", encoding="utf-8")
    (tmp_path / "shop" / "models.py").write_text("", encoding="utf-8")

    target = choose_test_target(tmp_path, "shop/models.py")

    assert target.path == "shop/tests/test_models.py"
    assert not target.exists
    assert target.label == "shop.tests.test_models"


def test_choose_test_target_uses_the_root_tests_directory(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_db.py").write_text("", encoding="utf-8")
    (tmp_path / "app.py").write_text("", encoding="utf-8")

    target = choose_test_target(tmp_path, "app.py")

    assert target.path == "tests/test_app.py"
    assert target.runner == "pytest"
    assert targeted_test_command(tmp_path, target)[1:4] == ["-m", "pytest", "-q"]


def test_test_write_directive_pins_one_file_and_its_style():
    target = choose_test_target(Path("/nonexistent"), "shop/models.py")
    directive = write_directive(target, existing_content="class X(TestCase): ...")
    assert "ONLY in `shop/tests.py`" in directive
    assert "Do not modify any other file" in directive
    assert "TestCase" in directive


# ------------------------------------------------------- workflow integration --
@dataclass
class _Provider:
    replies: list[str]
    model: str = "fake"
    calls: int = 0
    seen: list[list[ChatMessage]] = field(default_factory=list)

    def is_running(self) -> bool:
        return True

    def list_models(self):
        return [{"name": self.model}]

    def unload(self, model=None) -> None:
        return None

    def chat(self, messages, *, model=None, options=None, on_token=None, fmt=None):
        self.seen.append(list(messages))
        index = min(self.calls, len(self.replies) - 1)
        self.calls += 1
        return GenerationResult(
            text=self.replies[index], model=self.model, prompt_tokens=10, completion_tokens=5
        )


def _tool_context(root: Path) -> ToolContext:
    from devai.security.audit import AuditLog
    from devai.security.backup import SnapshotManager
    from devai.security.policy import SecurityPolicy

    settings = Settings(workspace_roots=str(root), data_dir=root / "data")
    settings.ensure_dirs()
    db_path = settings.data_path / "db" / "devai.db"
    open_db(db_path).close()
    return ToolContext(
        settings=settings,
        policy=SecurityPolicy(settings, approver=lambda request: True, base=root),
        audit=AuditLog(db_path),
        snapshots=SnapshotManager(settings.data_path / "snapshots", db_path=db_path),
        db_path=db_path,
        project_root=root,
    )


def test_workflow_creates_a_migration_when_the_task_is_migration_only(tmp_path):
    root = _django_project(tmp_path)
    models = root / "shop" / "models.py"
    models.write_text(
        models.read_text(encoding="utf-8") + "    stock = models.IntegerField(default=0)\n",
        encoding="utf-8",
    )
    context = _tool_context(root)
    noop = json.dumps(
        {
            "summary": "nothing to change",
            "edits": [
                {
                    "path": "shop/models.py",
                    "action": "replace",
                    "old": "NOT IN THE FILE",
                    "new": "X = 1",
                }
            ],
        }
    )
    provider = _Provider(["1. run makemigrations", noop])
    workflow = CodingWorkflow(provider, context, settings=context.settings, max_repairs=0)

    report = workflow.run(
        "Create the Django migration for the stock field that is already in shop/models.py"
    )

    assert report.status == "done", report.as_text()
    assert report.ok
    assert "migration-only" in report.answer
    assert (root / "shop" / "migrations" / "0001_initial.py").is_file()
    assert check_migrations(root).status == "clean"


def test_migration_fallback_keeps_the_no_edit_report_when_nothing_is_pending(tmp_path):
    root = _django_project(tmp_path)
    context = _tool_context(root)
    created, _output = create_migrations(root, apps=["shop"])
    assert created and check_migrations(root).status == "clean"
    noop = json.dumps(
        {
            "summary": "nothing",
            "edits": [
                {"path": "shop/models.py", "action": "replace", "old": "NOPE", "new": "X = 1"}
            ],
        }
    )
    provider = _Provider(["1. plan", noop])
    workflow = CodingWorkflow(provider, context, settings=context.settings, max_repairs=0)

    report = workflow.run("Add the migration for the stock field")

    assert report.status == "no-edits"
    assert "no edit passed validation" in report.error
    assert not any(step.name == "migration-create" for step in report.steps)


def test_workflow_creates_and_validates_the_migration_after_a_model_edit(tmp_path):
    root = _django_project(tmp_path)
    context = _tool_context(root)
    edit = json.dumps(
        {
            "summary": "add stock",
            "edits": [
                {
                    "path": "shop/models.py",
                    "action": "replace",
                    "old": "    name = models.CharField(max_length=20)",
                    "new": "    name = models.CharField(max_length=20)\n"
                    "    stock = models.IntegerField(default=0)",
                }
            ],
        }
    )
    provider = _Provider(["1. add a stock field to Product", edit])
    workflow = CodingWorkflow(provider, context, settings=context.settings, max_repairs=0)

    report = workflow.run("Add an integer field stock with default 0 to the Product model")

    assert report.status == "done", report.as_text()
    steps = {step.name: step for step in report.steps}
    assert steps["migrations"].status == "ok"
    assert steps["migration-create"].status == "ok"
    assert steps["migration-validate"].status == "ok"
    assert any("0001_initial" in path for path in report.files_changed)
    assert check_migrations(root).status == "clean"
