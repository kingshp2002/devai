"""Central configuration for DevAI.

Every tunable value comes from the environment (``DEVAI_*``) or a local ``.env``
file.  Modules never hard-code paths, model names or limits, which keeps the
system portable and makes the RAM/CPU trade-offs switchable without code edits.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Repository root: src/devai/config.py -> parents[2]
PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Runtime settings, validated once at startup."""

    model_config = SettingsConfigDict(
        env_prefix="DEVAI_",
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: str = "development"
    log_level: str = "INFO"
    data_dir: Path = Path("data")

    # --- LLM runtime -------------------------------------------------------
    ollama_host: str = "http://127.0.0.1:11434"
    model: str = "qwen2.5-coder:0.5b"
    fallback_model: str = "qwen2.5-coder:1.5b"
    embedding_model: str = "nomic-embed-text"

    # --- Generation defaults ----------------------------------------------
    num_ctx: int = 4096
    num_thread: int = 8
    temperature: float = 0.2
    top_p: float = 0.9
    max_tokens: int = 512
    keep_alive: str = "5m"
    #: Hard wall-clock limit for one generation (streaming included).
    request_timeout: float = Field(default=180.0, gt=0)
    #: Max silence between two stream chunks before the generation is abandoned.
    stream_idle_timeout: float = Field(default=120.0, gt=0)
    # Retries for transient transport failures (never for a rejected payload).
    max_retries: int = Field(default=2, ge=0, le=5)
    retry_backoff: float = Field(default=1.5, gt=0)

    # --- Security / limits -------------------------------------------------
    # ':' separated directories the agent is allowed to touch.
    # Empty means "only the project root".
    workspace_roots: str = ""
    require_confirmation: bool = True
    command_timeout: int = Field(default=60, gt=0)
    min_free_ram_mb: int = Field(default=500, ge=0)

    # --- Persistence / RAG -------------------------------------------------
    # Empty means <data_dir>/db/devai.db
    db_path: str = ""
    # Dimensionality of the hashed fallback embedding (ignored by Ollama models).
    embedding_dim: int = Field(default=512, ge=64, le=4096)
    chunk_chars: int = Field(default=1400, ge=200, le=8000)
    chunk_overlap: int = Field(default=120, ge=0, le=2000)
    rag_top_k: int = Field(default=6, ge=1, le=50)
    # Files larger than this are listed in the scan but never indexed.
    max_file_kb: int = Field(default=512, ge=1)
    # How many files to embed per batch while indexing.
    index_batch: int = Field(default=8, ge=1, le=64)

    # --- Agent -------------------------------------------------------------
    agent_max_steps: int = Field(default=8, ge=1, le=40)
    snapshot_limit: int = Field(default=50, ge=1)
    #: Tokens the agent may spend on retrieved project context per request.
    context_budget_tokens: int = Field(default=1400, ge=200, le=8000)
    #: How many repair rounds the coding workflow may attempt after a failed test.
    workflow_max_repairs: int = Field(default=2, ge=0, le=5)
    #: Attempts to obtain a schema-valid edit plan (first try + feedback retries).
    #: Three gives a 0.5B model one extra chance after a rejected target path.
    workflow_plan_attempts: int = Field(default=3, ge=1, le=4)
    #: Generation budget for one edit plan; too small truncates the JSON payload.
    workflow_edit_tokens: int = Field(default=1200, ge=200, le=4096)
    #: Tokens for showing the target file in full (with line numbers) before editing.
    workflow_expand_tokens: int = Field(default=1800, ge=200, le=8000)
    #: Run the existing tests before editing a test/bug task and feed real failures in.
    workflow_pretest: bool = True
    #: Keep the edits when verification fails (default: roll back to the checkpoint).
    workflow_keep_failed: bool = False
    #: Restore points kept on disk (oldest pruned first).
    checkpoint_limit: int = Field(default=30, ge=1)
    #: Wall-clock limit for one test/lint/check subprocess.
    check_timeout: int = Field(default=300, ge=5)

    @field_validator("num_ctx", "num_thread", "max_tokens")
    @classmethod
    def _must_be_positive(cls, value: int, info) -> int:
        if value <= 0:
            raise ValueError(f"{info.field_name} must be > 0, got {value}")
        return value

    @field_validator("temperature", "top_p")
    @classmethod
    def _must_be_unit_range(cls, value: float, info) -> float:
        if not 0.0 <= value <= 2.0:
            raise ValueError(f"{info.field_name} must be within [0, 2], got {value}")
        return value

    # --- Derived values ----------------------------------------------------
    @property
    def data_path(self) -> Path:
        """Absolute path of the data directory."""
        return self.data_dir if self.data_dir.is_absolute() else PROJECT_ROOT / self.data_dir

    @property
    def allowed_roots(self) -> tuple[Path, ...]:
        """Directories the tools are allowed to read/write."""
        if not self.workspace_roots.strip():
            return (PROJECT_ROOT,)
        return tuple(
            (
                Path(part).expanduser()
                if Path(part).expanduser().is_absolute()
                else PROJECT_ROOT / part
            ).resolve()
            for part in self.workspace_roots.split(":")  # ':' avoids JSON in .env
            if part.strip()
        )

    @property
    def generate_options(self) -> dict[str, int | float]:
        """Ollama ``options`` block built from the loaded settings."""
        return {
            "num_ctx": self.num_ctx,
            "num_thread": self.num_thread,
            "temperature": self.temperature,
            "top_p": self.top_p,
            "num_predict": self.max_tokens,
        }

    @property
    def database_path(self) -> Path:
        """Absolute SQLite file location."""
        if self.db_path.strip():
            candidate = Path(self.db_path).expanduser()
            return candidate if candidate.is_absolute() else PROJECT_ROOT / candidate
        return self.data_path / "db" / "devai.db"

    @property
    def min_model_free_mb(self) -> int:
        """Headroom to keep for the rest of the system while a model runs."""
        return self.min_free_ram_mb

    def ensure_dirs(self) -> Path:
        """Create the runtime directories (db, logs, reports, snapshots)."""
        for sub in ("", "logs", "reports", "db", "models", "snapshots", "cache"):
            (self.data_path / sub).mkdir(parents=True, exist_ok=True)
        return self.data_path


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings singleton."""
    return Settings()


def reset_settings_cache() -> None:
    """Clear the cached settings (used by tests and by config reloads)."""
    get_settings.cache_clear()
