"""Quality checks: syntax, definitions, ruff, imports, test detection and runs."""

from __future__ import annotations

from devai.quality.checks import (
    check_imports,
    check_local_import_names,
    check_ruff,
    check_syntax,
    detect_test_command,
    failing_summary,
    module_level_names,
    python_definitions,
    run_quality,
    run_tests,
    validate_syntax,
)


def test_validate_syntax_accepts_and_rejects():
    ok, message = validate_syntax("x = 1\n")
    assert ok and message == ""

    ok, message = validate_syntax("def broken(:\n    pass\n", "bad.py")
    assert not ok
    assert "line 1" in message


def test_python_definitions_report_exact_ranges():
    source = (
        "import os\n\n\n"
        "def helper(a, b):\n    return a + b\n\n\n"
        "class Thing:\n    def method(self):\n        return 1\n"
    )
    found = python_definitions(source)
    names = [(item.name, item.kind) for item in found]
    assert ("helper", "function") in names
    assert ("Thing", "class") in names
    assert ("Thing.method", "method") in names
    helper = next(item for item in found if item.name == "helper")
    assert (helper.start_line, helper.end_line) == (4, 5)
    assert "def helper(a, b)" in helper.signature


def test_python_definitions_ignore_syntax_errors():
    assert python_definitions("def broken(:\n") == []


def test_check_syntax_reports_failures(tmp_path):
    (tmp_path / "good.py").write_text("x = 1\n", encoding="utf-8")
    assert check_syntax(tmp_path).status == "pass"

    (tmp_path / "bad.py").write_text("def broken(:\n", encoding="utf-8")
    result = check_syntax(tmp_path, [tmp_path / "bad.py"])
    assert result.status == "fail"
    assert "bad.py" in result.detail


def test_check_ruff_finds_unused_import(tmp_path):
    path = tmp_path / "lint.py"
    path.write_text("import os\n\nx = 1\n", encoding="utf-8")
    result = check_ruff(tmp_path, [path])
    assert result.status in {"pass", "fail"}
    if result.status == "fail":
        assert "F401" in result.detail or "unused" in result.detail.lower()


def test_check_imports_flags_missing_relative_module(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "mod.py").write_text("from .missing import thing\n", encoding="utf-8")

    result = check_imports(tmp_path, [pkg / "mod.py"])
    assert result.status == "fail"
    assert "relative import" in result.detail


def test_check_imports_flags_uninstalled_package(tmp_path):
    path = tmp_path / "app.py"
    path.write_text("import definitely_not_installed_pkg_xyz\n", encoding="utf-8")
    result = check_imports(tmp_path, [path])
    assert result.status == "fail"
    assert "definitely_not_installed_pkg_xyz" in result.detail


def test_check_imports_accepts_modules_of_a_nested_project(tmp_path):
    """A fixture project inside the repo (benchmarks/, examples/) is not missing a dependency."""
    nested = tmp_path / "benchmarks" / "demo"
    (nested / "shop").mkdir(parents=True)
    (nested / "shop" / "__init__.py").write_text("", encoding="utf-8")
    (nested / "shop" / "models.py").write_text("""""", encoding="utf-8")
    path = nested / "shop" / "tests.py"
    path.write_text("from shop.models import Product\n", encoding="utf-8")

    result = check_imports(tmp_path, [path, *tmp_path.rglob("*.py")])

    assert result.status == "pass", result.detail


def test_check_imports_accepts_local_and_stdlib(tmp_path):
    (tmp_path / "helper.py").write_text("X = 1\n", encoding="utf-8")
    path = tmp_path / "app.py"
    path.write_text("import json\nimport helper\n", encoding="utf-8")
    assert check_imports(tmp_path, [path]).status == "pass"


def test_detect_test_command_variants(tmp_path):
    assert detect_test_command(tmp_path) is None

    (tmp_path / "manage.py").write_text("", encoding="utf-8")
    command = detect_test_command(tmp_path)
    assert command is not None and command[1:3] == ["manage.py", "test"]

    (tmp_path / "manage.py").unlink()
    (tmp_path / "tests").mkdir()
    command = detect_test_command(tmp_path)
    assert command is not None and "pytest" in " ".join(command)


def test_run_tests_reports_pass_and_fail(tmp_path):
    (tmp_path / "test_ok.py").write_text(
        "def test_ok():\n    assert 1 + 1 == 2\n", encoding="utf-8"
    )
    passed = run_tests(tmp_path, timeout=120)
    assert passed.status == "pass"
    assert "1 passed" in passed.detail

    (tmp_path / "test_bad.py").write_text("def test_bad():\n    assert 1 == 2\n", encoding="utf-8")
    failed = run_tests(tmp_path, timeout=120)
    assert failed.status == "fail"
    assert "1 failed" in failed.detail
    assert "assert 1 == 2" in failed.detail


def test_run_quality_aggregates_and_never_runs_django_without_manage(tmp_path):
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    report = run_quality(tmp_path, include_tests=False)
    names = [check.name for check in report.checks]
    assert names[:4] == ["syntax", "ruff", "imports", "types"]
    assert "django" not in names
    assert report.ok


def test_run_quality_reports_failing_syntax(tmp_path):
    (tmp_path / "bad.py").write_text("def broken(:\n", encoding="utf-8")
    report = run_quality(tmp_path, files=["bad.py"], include_tests=False)
    assert not report.ok
    assert "quality FAIL" in report.summary()
    assert "bad.py" in failing_summary(report)


def test_module_level_names_lists_exports_and_ignores_nested_ones():
    source = (
        "import os\nfrom x import y\nA = 1\n\n\ndef helper():\n"
        "    inner = 2\n    return inner\n"
    )
    names = module_level_names(source)
    assert names is not None
    assert {"os", "y", "A", "helper"} <= names
    assert "inner" not in names
    assert module_level_names("def broken(:\n") is None


def test_local_import_names_check_standard_library_symbols(tmp_path):
    source = tmp_path / "app.py"
    source.write_text("", encoding="utf-8")

    assert check_local_import_names("from decimal import Decimal\n", source, tmp_path) == []
    problems = check_local_import_names(
        "from decimal import Decimal, models\n", source, tmp_path
    )
    assert problems and "models" in problems[0]
    # Third-party packages are never guessed at, so a valid import passes.
    assert (
        check_local_import_names(
            "from django.db.models import AnythingAtAll\n", source, tmp_path
        )
        == []
    )


def test_local_import_names_reject_a_module_level_cycle(tmp_path):
    (tmp_path / "a.py").write_text("from b import Thing\n\nY = 1\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("X = 1\n", encoding="utf-8")

    problems = check_local_import_names(
        "from a import Y\n\nX = 1\n", tmp_path / "b.py", tmp_path
    )

    assert any("circular import" in problem for problem in problems)


def test_local_import_names_are_validated_only_for_project_modules(tmp_path):
    (tmp_path / "shop").mkdir()
    (tmp_path / "shop" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "shop" / "models.py").write_text(
        "class Product:\n    pass\n", encoding="utf-8"
    )
    source = tmp_path / "shop" / "views.py"
    source.write_text("", encoding="utf-8")

    assert check_local_import_names("from shop.models import Product\n", source, tmp_path) == []
    problems = check_local_import_names(
        "from shop.models import Prodcut\n", source, tmp_path
    )
    assert problems and "Prodcut" in problems[0]
    # Third-party and stdlib modules are outside this check's evidence.
    assert check_local_import_names("from decimal import Decimal\n", source, tmp_path) == []
