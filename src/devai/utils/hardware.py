"""Hardware and memory inspection.

DevAI targets Linux and has a hard RAM budget, so it reads ``/proc`` directly
instead of pulling in ``psutil``.  These helpers are the single source of truth
for "how much memory is actually free" and "how much RSS is the model using".
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass
from pathlib import Path

_KIB = 1024
_MIB = 1024 * 1024


def _read_first_line(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()[0].strip()
    except (OSError, IndexError):
        return ""


def read_meminfo() -> dict[str, int]:
    """Parse ``/proc/meminfo`` into bytes keyed by field name (without ':').

    Returns an empty dict on non-Linux systems; callers must handle that.
    """
    info: dict[str, int] = {}
    try:
        with open("/proc/meminfo", encoding="utf-8") as handle:
            for line in handle:
                name, _, rest = line.partition(":")
                parts = rest.split()
                if parts and parts[0].isdigit():
                    info[name.strip()] = int(parts[0]) * _KIB
    except OSError:
        return {}
    return info


def available_ram_mb() -> int:
    """Best estimate of RAM available to a new process, in MB."""
    return read_meminfo().get("MemAvailable", 0) // _MIB


def has_ram_headroom(min_free_mb: int) -> bool:
    """True when it is safe to start a memory-hungry operation."""
    available = available_ram_mb()
    return available == 0 or available >= min_free_mb


def cpu_threads() -> int:
    return os.cpu_count() or 1


def physical_cores() -> int:
    """Number of physical cores (falls back to logical count)."""
    try:
        text = Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return cpu_threads()
    pairs: set[tuple[str, str]] = set()
    for block in text.split("\n\n"):
        physical = ""
        core = ""
        for line in block.splitlines():
            key, _, value = line.partition(":")
            key = key.strip()
            if key == "physical id":
                physical = value.strip()
            elif key == "core id":
                core = value.strip()
        if physical and core:
            pairs.add((physical, core))
    return len(pairs) or cpu_threads()


def cpu_model() -> str:
    """CPU model string from ``/proc/cpuinfo`` (first ``model name`` line)."""
    try:
        for line in (
            Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="replace").splitlines()
        ):
            if line.lower().startswith("model name"):
                return line.split(":", 1)[1].strip() or "unknown"
    except OSError:
        pass
    return "unknown"


def _process_name(pid: str) -> str:
    try:
        return Path(f"/proc/{pid}/comm").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _process_rss_mb(pid: str) -> float:
    """Resident set size of a process in MB, read from /proc/<pid>/status."""
    try:
        with open(f"/proc/{pid}/status", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024
    except (OSError, ValueError, IndexError):
        return 0.0
    return 0.0


def process_rss_mb(names: tuple[str, ...] = ("ollama",)) -> dict[int, tuple[str, float]]:
    """Map pid -> (process name, RSS MB) for processes whose name matches a prefix.

    ``ollama`` covers both the server (``ollama``) and its inference runner
    (``ollama_llama_server``, truncated to 15 chars by the kernel).
    """
    found: dict[int, tuple[str, float]] = {}
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        name = _process_name(entry.name)
        if name and name.startswith(names):
            found[int(entry.name)] = (name, _process_rss_mb(entry.name))
    return found


def total_rss_mb(names: tuple[str, ...] = ("ollama",)) -> float:
    """Summed RSS of all matching processes in MB."""
    return round(sum(rss for _, rss in process_rss_mb(names).values()), 1)


def _process_cmdline(pid: str) -> list[str]:
    """argv of a process, read from /proc/<pid>/cmdline (NUL separated)."""
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return []
    return [part.decode("utf-8", "replace") for part in raw.split(b"\0") if part]


def _is_llm_backend(name: str) -> bool:
    """True for Ollama's server and the helper that actually holds the weights."""
    base = name.lower()
    return base.startswith("ollama") or base.startswith("llama")


def ollama_processes() -> dict[int, tuple[str, float]]:
    """Map pid -> (label, RSS MB) for every process belonging to Ollama.

    Matching on ``comm`` alone underestimates memory: current Ollama builds
    load the weights in a separate runner (``llama-server`` /
    ``ollama_llama_server``) whose short name does not always start with
    ``ollama``.  So we look at both the comm name and argv[0].
    """
    me = str(os.getpid())
    found: dict[int, tuple[str, float]] = {}
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit() or entry.name == me:
            continue
        comm = _process_name(entry.name)
        cmdline = _process_cmdline(entry.name)
        argv0 = Path(cmdline[0]).name if cmdline else ""
        if not (_is_llm_backend(comm) or _is_llm_backend(argv0)):
            continue
        found[int(entry.name)] = (comm or argv0, _process_rss_mb(entry.name))
    return found


def ollama_rss_mb() -> float:
    """Total resident memory of the Ollama stack in MB (server + model runner)."""
    return round(sum(rss for _, rss in ollama_processes().values()), 1)


@dataclass(slots=True)
class HardwareSnapshot:
    """Point-in-time view of the machine, suitable for JSON reports."""

    os_name: str
    kernel: str
    arch: str
    cpu_model: str
    physical_cores: int
    logical_threads: int
    ram_total_mb: int
    ram_available_mb: int
    swap_total_mb: int
    swap_free_mb: int
    disk_total_gb: float
    disk_free_gb: float

    @classmethod
    def capture(cls, path: Path | None = None) -> HardwareSnapshot:
        mem = read_meminfo()
        target = path or Path.cwd()
        try:
            usage = os.statvfs(target)
            disk_total = usage.f_blocks * usage.f_frsize / 1e9
            disk_free = usage.f_bavail * usage.f_frsize / 1e9
        except OSError:
            disk_total = disk_free = 0.0

        os_name = "unknown"
        try:
            for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
                if line.startswith("PRETTY_NAME="):
                    os_name = line.split("=", 1)[1].strip('"')
                    break
        except OSError:
            pass

        return cls(
            os_name=os_name,
            kernel=os.uname().release,
            arch=os.uname().machine,
            cpu_model=cpu_model(),
            physical_cores=physical_cores(),
            logical_threads=cpu_threads(),
            ram_total_mb=mem.get("MemTotal", 0) // _MIB,
            ram_available_mb=mem.get("MemAvailable", 0) // _MIB,
            swap_total_mb=mem.get("SwapTotal", 0) // _MIB,
            swap_free_mb=mem.get("SwapFree", 0) // _MIB,
            disk_total_gb=round(disk_total, 1),
            disk_free_gb=round(disk_free, 1),
        )

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def recommend_model_class(available_mb: int) -> str:
    """Very rough model-size guidance from free RAM (real numbers come from benchmarks)."""
    if available_mb < 1200:
        return "0.5B-q4 (1.5B will swap; not recommended right now)"
    if available_mb < 3000:
        return "0.5B-q4 or 1.5B-q4 with num_ctx<=4096"
    return "up to 3B-q4 with num_ctx<=8192"
