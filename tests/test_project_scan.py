"""Project scan: ignore rules, file walk and profile detection."""

from __future__ import annotations

import codecs
from pathlib import Path

import pytest

from devai.project.ignore import IgnoreRules, is_binary_path, looks_binary, parse_rules
from devai.project.scanner import (
    BinaryFileError,
    detect_language,
    iter_project_files,
    read_text_file,
    scan_project,
)


def _project(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("def main():\n    return 1\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("# demo\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "demo"\ndependencies = ["django>=5", "pytest"]\n', encoding="utf-8"
    )
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "junk.js").write_text("x\n", encoding="utf-8")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "app.pyc").write_bytes(b"\x00\x01")
    (tmp_path / "big.tar.zst").write_bytes(b"\x00")
    return tmp_path


def test_default_ignores_dependency_and_cache_dirs(tmp_path):
    root = _project(tmp_path)
    rules = IgnoreRules(root)

    assert rules.is_ignored(root / "node_modules")
    assert rules.is_ignored(root / "node_modules" / "junk.js")
    assert rules.is_ignored(root / "__pycache__" / "app.pyc")
    assert rules.is_ignored(root / "big.tar.zst")
    assert not rules.is_ignored(root / "src" / "app.py")


def test_gitignore_rules_and_negation(tmp_path):
    (tmp_path / ".gitignore").write_text("*.log\n!keep.log\nbuild/\n", encoding="utf-8")
    (tmp_path / "a.log").write_text("x", encoding="utf-8")
    (tmp_path / "keep.log").write_text("x", encoding="utf-8")
    (tmp_path / "build").mkdir()
    (tmp_path / "build" / "out.txt").write_text("x", encoding="utf-8")
    (tmp_path / "main.py").write_text("x", encoding="utf-8")

    rules = IgnoreRules(tmp_path)
    assert rules.is_ignored(tmp_path / "a.log")
    assert not rules.is_ignored(tmp_path / "keep.log")
    assert rules.is_ignored(tmp_path / "build")
    assert rules.is_ignored(tmp_path / "build" / "out.txt")
    assert not rules.is_ignored(tmp_path / "main.py")


def test_paths_outside_root_are_ignored(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    other = tmp_path / "other.txt"
    other.write_text("x", encoding="utf-8")
    assert IgnoreRules(root).is_ignored(other)


def test_parse_rules_skips_comments_and_blanks():
    rules = parse_rules(["# comment", "", "  ", "*.pyc", "!important.pyc"])
    assert len(rules) == 2
    assert rules[1].negate is True


def test_iter_project_files_respects_ignores(tmp_path):
    root = _project(tmp_path)
    names = {path.name for path in iter_project_files(root)}
    assert {"app.py", "README.md", "pyproject.toml"} <= names
    assert "junk.js" not in names
    assert "big.tar.zst" not in names


def test_iter_project_files_respects_size_limit(tmp_path):
    (tmp_path / "small.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "large.py").write_text("x = 1\n" * 400, encoding="utf-8")
    names = {path.name for path in iter_project_files(tmp_path, max_file_kb=1)}
    assert "small.py" in names
    assert "large.py" not in names


def test_scan_project_detects_language_framework_and_deps(tmp_path):
    root = _project(tmp_path)
    profile = scan_project(root, include_tree=False)

    assert profile.root == str(root.resolve())
    assert profile.languages.get("Python", 0) >= 1
    assert "Django" in profile.frameworks
    assert "pytest" in profile.frameworks
    assert any("django" in dep for dep in profile.dependencies.get("pyproject.toml", []))
    assert "pyproject.toml" in profile.important_files
    assert profile.stats["files"] >= 3
    assert "files" in profile.summary_line()


def test_scan_project_rejects_missing_directory(tmp_path):
    try:
        scan_project(tmp_path / "nope")
    except NotADirectoryError:
        return
    raise AssertionError("expected NotADirectoryError")


def test_language_and_binary_helpers():
    assert detect_language(Path("a.py")) == "Python"
    assert detect_language(Path("a.tsx")) == "TypeScript"
    assert detect_language(Path("a.unknown")) == "Other"
    assert is_binary_path(Path("logo.png"))
    assert not is_binary_path(Path("app.py"))
    assert looks_binary(b"\x00\x01\x02")
    assert not looks_binary(b"def main():\n    return 1\n")


def test_looks_binary_accepts_unicode_text():
    assert not looks_binary("سلام دنیا\n".encode())
    assert not looks_binary("混合 Persian and English ✅\n".encode() * 500)
    assert not looks_binary("Привет мир\n".encode())
    assert not looks_binary(b"")
    assert not looks_binary(codecs.BOM_UTF8 + "سلام".encode())
    # A multi-byte character cut by the sample boundary is not an error.
    assert not looks_binary("گرما".encode()[:5])
    assert looks_binary(bytes(range(1, 32)) * 4)
    assert looks_binary(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)


def test_read_text_file_decodes_unicode_bom_and_empty(tmp_path):
    persian = tmp_path / "farsi.md"
    persian.write_text("# عنوان\n\nمتن فارسی ۱۲۳\n", encoding="utf-8")
    assert read_text_file(persian) == "# عنوان\n\nمتن فارسی ۱۲۳\n"

    mixed = tmp_path / "mixed.txt"
    mixed.write_text("hello دنیا — 42 ✅\n", encoding="utf-8")
    assert read_text_file(mixed) == "hello دنیا — 42 ✅\n"

    bom = tmp_path / "bom.txt"
    bom.write_bytes(codecs.BOM_UTF8 + "سلام".encode())
    assert read_text_file(bom) == "سلام"

    empty = tmp_path / "empty.txt"
    empty.write_bytes(b"")
    assert read_text_file(empty) == ""


def test_read_text_file_rejects_binary_and_invalid_utf8(tmp_path):
    binary = tmp_path / "blob.bin"
    binary.write_bytes(bytes(range(256)) * 4)
    with pytest.raises(BinaryFileError, match="binary"):
        read_text_file(binary)

    broken = tmp_path / "broken.txt"
    broken.write_bytes(b"ok \xff\xfe not utf-8\n")
    with pytest.raises(BinaryFileError, match="UTF-8"):
        read_text_file(broken)

    # A legacy single-byte encoding (here Windows-1256 Persian) is not mangled.
    legacy = tmp_path / "legacy.txt"
    legacy.write_bytes("سلام\n".encode("cp1256"))
    with pytest.raises(BinaryFileError, match="binary"):
        read_text_file(legacy)

    # A NUL after the old 4 KiB sample window is still caught.
    late_nul = tmp_path / "late-nul.txt"
    late_nul.write_bytes(b"a" * 10_000 + b"\x00" + b"b" * 10)
    with pytest.raises(BinaryFileError, match="binary"):
        read_text_file(late_nul)


def test_read_text_file_truncation_keeps_characters_whole(tmp_path):
    path = tmp_path / "long.txt"
    path.write_text("سلام " * 10, encoding="utf-8")
    assert read_text_file(path, max_bytes=7) == "سلا"
