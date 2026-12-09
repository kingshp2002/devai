from __future__ import annotations

import os

import pytest

from devai.config import PROJECT_ROOT, Settings, get_settings, reset_settings_cache


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for key in list(os.environ):
        if key.startswith("DEVAI_"):
            monkeypatch.delenv(key, raising=False)
    reset_settings_cache()
    yield
    reset_settings_cache()


def test_defaults_match_the_phase1_profile():
    settings = Settings(_env_file=None)
    assert settings.model == "qwen2.5-coder:0.5b"
    assert settings.fallback_model == "qwen2.5-coder:1.5b"
    assert settings.num_ctx == 4096
    assert settings.num_thread == 8
    assert settings.require_confirmation is True


def test_env_overrides_are_applied(monkeypatch):
    monkeypatch.setenv("DEVAI_NUM_CTX", "2048")
    monkeypatch.setenv("DEVAI_MODEL", "qwen2.5-coder:1.5b")
    settings = Settings(_env_file=None)
    assert settings.num_ctx == 2048
    assert settings.model == "qwen2.5-coder:1.5b"


def test_invalid_context_is_rejected(monkeypatch):
    monkeypatch.setenv("DEVAI_NUM_CTX", "0")
    with pytest.raises(ValueError):
        Settings(_env_file=None)


def test_allowed_roots_defaults_to_project_root():
    settings = Settings(_env_file=None)
    assert settings.allowed_roots == (PROJECT_ROOT,)


def test_allowed_roots_from_env(monkeypatch):
    monkeypatch.setenv("DEVAI_WORKSPACE_ROOTS", "/tmp/one:/tmp/two")
    settings = Settings(_env_file=None)
    assert [str(p) for p in settings.allowed_roots] == ["/tmp/one", "/tmp/two"]


def test_generate_options_are_ollama_ready():
    options = Settings(_env_file=None).generate_options
    assert options["num_ctx"] == 4096
    assert options["num_predict"] == 512
    assert set(options) == {"num_ctx", "num_thread", "temperature", "top_p", "num_predict"}


def test_settings_singleton_is_cached():
    assert get_settings() is get_settings()


def test_ensure_dirs_creates_runtime_layout(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVAI_DATA_DIR", str(tmp_path / "data"))
    settings = Settings(_env_file=None)
    settings.ensure_dirs()
    for sub in ("logs", "reports", "db", "models", "snapshots"):
        assert (tmp_path / "data" / sub).is_dir()
