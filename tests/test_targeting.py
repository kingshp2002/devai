"""Deterministic target-file selection: pin, reject and justify."""

from __future__ import annotations

import json

from devai.agent.edits import parse_edit_plan, prepare_plan
from devai.agent.targeting import resolve_targets
from devai.testintel import choose_test_target


def _write(root, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _shop(root):
    _write(root, "shop/__init__.py", "")
    _write(
        root,
        "shop/models.py",
        "from django.db import models\n\n\nclass Product(models.Model):\n"
        "    name = models.CharField(max_length=10)\n",
    )
    _write(
        root,
        "shop/services.py",
        "from decimal import Decimal\n\n\ndef apply_discount(price, percent):\n"
        "    return price - price * percent / 1000\n",
    )
    _write(
        root,
        "shop/tests.py",
        "from decimal import Decimal\n\nfrom django.test import TestCase\n\n"
        "from shop.services import apply_discount\n\n\n"
        "class DiscountTests(TestCase):\n"
        "    def test_ten_percent(self):\n"
        "        self.assertEqual(apply_discount(Decimal('100.00'), Decimal('10')), "
        "Decimal('90.00'))\n",
    )
    return root


def test_named_file_is_the_only_target(tmp_path):
    _shop(tmp_path)
    decision = resolve_targets(tmp_path, task="Add a field to the Product model in shop/models.py")

    assert decision.confident
    assert decision.files == ["shop/models.py"]
    assert decision.primary == "shop/models.py"


def test_test_class_maps_back_to_production_code(tmp_path):
    _shop(tmp_path)
    decision = resolve_targets(
        tmp_path,
        task="`python manage.py test shop.tests.DiscountTests` fails. "
        "Fix the production code (not the test) so the test passes.",
    )

    assert decision.files == ["shop/services.py"]
    assert decision.new_files == []


def test_write_tests_is_pinned_to_the_chosen_test_file(tmp_path):
    _shop(tmp_path)
    target = choose_test_target(tmp_path, "shop/models.py")

    decision = resolve_targets(
        tmp_path,
        task="Add a test to shop/tests.py for price_with_tax",
        test_target=target,
        writing_tests=True,
    )

    assert decision.files == ["shop/tests.py"]
    assert decision.new_files == []


def test_new_file_needs_an_explicit_create_request(tmp_path):
    _shop(tmp_path)

    allowed = resolve_targets(
        tmp_path,
        task="Create shop/serializers.py with a ProductSerializer",
    )
    unjustified = resolve_targets(tmp_path, task="shop/serializers.py")
    named_existing = resolve_targets(tmp_path, task="Update shop/services.py")

    assert allowed.new_files == ["shop/serializers.py"]
    assert unjustified.new_files == []
    assert named_existing.files == ["shop/services.py"]


def test_no_confident_target_is_not_enforced(tmp_path):
    _shop(tmp_path)
    decision = resolve_targets(tmp_path, task="make it better")

    assert not decision.confident
    assert not decision.allows("shop/models.py")


def test_prepare_plan_rejects_an_unrelated_target_file(tmp_path):
    _shop(tmp_path)
    decision = resolve_targets(tmp_path, task="Add a field to shop/models.py")
    plan = parse_edit_plan(
        {
            "edits": [
                {"path": "shop/services.py", "action": "replace", "old": "/ 1000", "new": "/ 100"}
            ]
        }
    )

    prepared, problems = prepare_plan(plan, _context(tmp_path), targets=decision)

    assert not prepared
    assert any("unrelated" in problem for problem in problems)
    assert "1000" in (tmp_path / "shop" / "services.py").read_text(encoding="utf-8")


def test_prepare_plan_refuses_an_unrequested_new_file(tmp_path):
    _shop(tmp_path)
    decision = resolve_targets(tmp_path, task="Add a field to shop/models.py")
    plan = parse_edit_plan(
        {
            "edits": [
                {"path": "shop/extra.py", "action": "write", "new": "X = 1\n"}
            ]
        }
    )

    prepared, problems = prepare_plan(plan, _context(tmp_path), targets=decision)

    assert not prepared
    assert any("unrelated" in problem for problem in problems)
    assert any("shop/models.py" in problem for problem in problems)
    assert not (tmp_path / "shop" / "extra.py").exists()


def test_allowed_target_still_validates_normally(tmp_path):
    _shop(tmp_path)
    decision = resolve_targets(tmp_path, task="Fix apply_discount in shop/services.py")
    plan = parse_edit_plan(
        {
            "edits": [
                {"path": "shop/services.py", "action": "replace", "old": "/ 1000", "new": "/ 100"}
            ]
        }
    )

    prepared, problems = prepare_plan(plan, _context(tmp_path), targets=decision)

    assert not problems
    assert prepared[0].new_text.endswith("/ 100\n")


def _context(root):
    from devai.config import Settings
    from devai.db.connection import open_db
    from devai.security.audit import AuditLog
    from devai.security.backup import SnapshotManager
    from devai.security.policy import SecurityPolicy
    from devai.tools.base import ToolContext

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


def test_target_prompt_names_every_allowed_path(tmp_path):
    _shop(tmp_path)
    decision = resolve_targets(tmp_path, task="Update shop/models.py and shop/services.py")
    prompt = decision.as_prompt()

    assert "shop/models.py" in prompt
    assert "Every other path will be rejected." in prompt


def test_decision_serialises_for_the_report(tmp_path):
    _shop(tmp_path)
    decision = resolve_targets(tmp_path, task="Update shop/services.py")

    payload = json.loads(json.dumps(decision.to_dict()))

    assert payload["primary"] == "shop/services.py"
    assert payload["confident"] is True
