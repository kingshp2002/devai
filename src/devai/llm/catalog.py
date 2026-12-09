"""Known local models, their cost, and the policy that picks one.

Nothing is downloaded automatically: pulling a model is an explicit user
action.  The catalog only answers "what fits in RAM right now?".

Numbers marked ``measured`` come from ``data/reports/benchmark-*.json`` on this
machine; the rest are conservative estimates and are labelled as such.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

from devai.llm.ollama_client import normalize_model_name
from devai.utils.resources import estimate_model_ram_mb

DEFAULT_RESERVE_MB = 500


@dataclass(frozen=True, slots=True)
class ModelSpec:
    """Static facts about a model plus what it costs to run here."""

    name: str
    params_b: float
    quant: str
    disk_mb: int
    speed_class: str  # fast | medium | slow
    quality_class: str  # basic | good | strong
    measured: bool = False
    notes: str = ""
    peak_rss_mb: int = 0
    ttft_s: float = 0.0
    tps: float = 0.0

    def ram_estimate_mb(self, num_ctx: int) -> int:
        """Measured peak when available, otherwise a formula estimate."""
        return self.peak_rss_mb or estimate_model_ram_mb(self.params_b, num_ctx)

    def to_dict(self, *, num_ctx: int = 4096) -> dict[str, object]:
        data = asdict(self)
        data["ram_estimate_mb"] = self.ram_estimate_mb(num_ctx)
        return data


CATALOG: dict[str, ModelSpec] = {
    "qwen2.5-coder:0.5b": ModelSpec(
        name="qwen2.5-coder:0.5b",
        params_b=0.5,
        quant="Q4_K_M",
        disk_mb=380,
        speed_class="fast",
        quality_class="basic",
        measured=True,
        # Measured 2026-12-02 on i5-13420H / 7 GB RAM (benchmark-20261202-002843).
        peak_rss_mb=560,
        tps=22.3,
        ttft_s=0.56,
        notes="Default. Only model that leaves usable headroom on 7 GB RAM.",
    ),
    "qwen2.5-coder:1.5b": ModelSpec(
        name="qwen2.5-coder:1.5b",
        params_b=1.5,
        quant="Q4_K_M",
        disk_mb=986,
        speed_class="medium",
        quality_class="good",
        notes="Fallback. Needs the browser closed; verify with benchmark before use.",
    ),
    "qwen2.5-coder:3b": ModelSpec(
        name="qwen2.5-coder:3b",
        params_b=3.0,
        quant="Q4_K_M",
        disk_mb=1900,
        speed_class="slow",
        quality_class="strong",
        notes="Does not fit 7 GB RAM with a 4096-token context; listed for reference.",
    ),
    "llama3.2:1b": ModelSpec(
        name="llama3.2:1b",
        params_b=1.2,
        quant="Q4_K_M",
        disk_mb=800,
        speed_class="medium",
        quality_class="basic",
        notes="General chat; weaker at code than the qwen-coder family.",
    ),
}


def get_spec(name: str) -> ModelSpec | None:
    tag = normalize_model_name(name)
    return CATALOG.get(tag) or next(
        (spec for key, spec in CATALOG.items() if normalize_model_name(key) == tag), None
    )


def catalog_specs() -> list[ModelSpec]:
    return list(CATALOG.values())


def fits(
    spec: ModelSpec, available_mb: int, *, num_ctx: int = 4096, reserve_mb: int = DEFAULT_RESERVE_MB
) -> bool:
    if available_mb <= 0:  # unknown (non-Linux)
        return True
    return spec.ram_estimate_mb(num_ctx) + reserve_mb <= available_mb


def recommend(
    available_mb: int,
    *,
    num_ctx: int = 4096,
    prefer: str | None = None,
    reserve_mb: int = DEFAULT_RESERVE_MB,
) -> ModelSpec | None:
    """Pick the preferred model if it fits, else the best that does."""
    if prefer:
        spec = get_spec(prefer)
        if spec and fits(spec, available_mb, num_ctx=num_ctx, reserve_mb=reserve_mb):
            return spec
    ranked = sorted(
        (
            s
            for s in CATALOG.values()
            if fits(s, available_mb, num_ctx=num_ctx, reserve_mb=reserve_mb)
        ),
        key=lambda s: (s.params_b, s.disk_mb),
    )
    return ranked[-1] if ranked else None
