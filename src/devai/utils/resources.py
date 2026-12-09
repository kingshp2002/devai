"""RAM budgeting.

Loading a model that does not fit is the single fastest way to freeze this
laptop (7 GB RAM, 4 GB swap).  Every expensive operation therefore asks
:func:`require_headroom` first and fails with an actionable message instead of
letting the kernel start swapping.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

from devai.errors import InsufficientRamError
from devai.utils.hardware import read_meminfo

_MIB = 1024 * 1024

#: Rough fixed overhead of an Ollama process + runtime (measured ~120 MB idle).
RUNTIME_OVERHEAD_MB = 120
#: q4_k_m weights land near 0.75 MB per million parameters including overhead.
WEIGHTS_MB_PER_B = 750
#: KV cache grows linearly with context; this constant is a conservative fit
#: for grouped-query models (qwen2.5 family) at f16.
KV_MB_PER_KTX_PER_B = 40


@dataclass(slots=True)
class RamState:
    """Snapshot of memory pressure used for decisions and reports."""

    total_mb: int
    available_mb: int
    swap_total_mb: int
    swap_free_mb: int

    @property
    def swap_used_pct(self) -> float:
        if not self.swap_total_mb:
            return 0.0
        return round(100 * (1 - self.swap_free_mb / self.swap_total_mb), 1)

    @property
    def used_pct(self) -> float:
        if not self.total_mb:
            return 0.0
        return round(100 * (1 - self.available_mb / self.total_mb), 1)

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def ram_state() -> RamState:
    info = read_meminfo()
    return RamState(
        total_mb=info.get("MemTotal", 0) // _MIB,
        available_mb=info.get("MemAvailable", 0) // _MIB,
        swap_total_mb=info.get("SwapTotal", 0) // _MIB,
        swap_free_mb=info.get("SwapFree", 0) // _MIB,
    )


def estimate_model_ram_mb(params_b: float, num_ctx: int) -> int:
    """Estimate peak RSS for a q4 model with the given context window."""
    weights = params_b * WEIGHTS_MB_PER_B
    kv_cache = params_b * (num_ctx / 1024) * KV_MB_PER_KTX_PER_B
    return int(round(weights + kv_cache + RUNTIME_OVERHEAD_MB))


def headroom_ok(min_free_mb: int, *, state: RamState | None = None) -> tuple[bool, str]:
    """Tell whether ``min_free_mb`` can be reserved right now."""
    state = state or ram_state()
    if state.available_mb == 0:  # non-Linux / unreadable /proc: do not block
        return True, "RAM unknown (non-Linux); proceeding"
    if state.available_mb < min_free_mb:
        return (
            False,
            f"only {state.available_mb} MB RAM available, need {min_free_mb} MB "
            f"(swap {state.swap_used_pct}% used)",
        )
    return True, f"{state.available_mb} MB available"


def require_headroom(min_free_mb: int, *, context: str = "") -> RamState:
    """Raise :class:`InsufficientRamError` when memory is too tight."""
    state = ram_state()
    ok, detail = headroom_ok(min_free_mb, state=state)
    if not ok:
        prefix = f"{context}: " if context else ""
        raise InsufficientRamError(
            f"{prefix}{detail}. Free memory (close browsers) or lower DEVAI_NUM_CTX."
        )
    return state


def require_model_fit(estimated_mb: int, *, reserve_mb: int, context: str = "") -> RamState:
    """Check that a model's estimated footprint plus a reserve fits."""
    return require_headroom(estimated_mb + reserve_mb, context=context)


def format_ram(state: RamState) -> str:
    return (
        f"{state.available_mb}/{state.total_mb} MB free "
        f"({state.used_pct}% used), swap {state.swap_used_pct}% used"
    )
