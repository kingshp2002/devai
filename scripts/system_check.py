#!/usr/bin/env python3
"""Phase 1 / step 1: inspect the machine and report what DevAI can do here.

Usage:
    .venv/bin/python scripts/system_check.py [--json PATH]

Prints a human-readable report and optionally stores it as JSON under
``data/reports/``.  It never modifies the system.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from devai.config import PROJECT_ROOT, get_settings  # noqa: E402
from devai.llm import OllamaClient, OllamaError  # noqa: E402
from devai.utils.hardware import (  # noqa: E402
    HardwareSnapshot,
    ollama_processes,
    ollama_rss_mb,
    recommend_model_class,
)


def collect() -> dict[str, object]:
    settings = get_settings()
    snap = HardwareSnapshot.capture(settings.data_path)
    report: dict[str, object] = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "hardware": snap.to_dict(),
        "python": sys.version.split()[0],
        "config": {
            "model": settings.model,
            "fallback_model": settings.fallback_model,
            "num_ctx": settings.num_ctx,
            "num_thread": settings.num_thread,
            "ollama_host": settings.ollama_host,
            "data_dir": str(settings.data_path),
            "allowed_roots": [str(p) for p in settings.allowed_roots],
        },
        "model_guidance": recommend_model_class(snap.ram_available_mb),
        "ollama": {"reachable": False, "version": None, "models": [], "loaded": []},
    }

    client = OllamaClient(settings)
    try:
        ollama_info = report["ollama"]
        assert isinstance(ollama_info, dict)
        ollama_info["version"] = client.version()
        ollama_info["reachable"] = True
        ollama_info["models"] = [
            {
                "name": m.get("name"),
                "size_mb": round(int(m.get("size", 0)) / (1024 * 1024), 1),
                "params": (m.get("details") or {}).get("parameter_size"),
                "quant": (m.get("details") or {}).get("quantization_level"),
            }
            for m in client.list_models()
        ]
        ollama_info["loaded"] = [
            {"pid": pid, "name": name, "rss_mb": round(rss, 1)}
            for pid, (name, rss) in ollama_processes().items()
        ]
        ollama_info["rss_mb"] = ollama_rss_mb()
    except OllamaError:
        pass
    finally:
        client.close()

    return report


def render(report: dict[str, object]) -> str:
    hw = report["hardware"]
    cfg = report["config"]
    oll = report["ollama"]
    assert isinstance(hw, dict) and isinstance(cfg, dict) and isinstance(oll, dict)

    lines = [
        "DevAI - system check",
        "=" * 60,
        f"OS            : {hw['os_name']} ({hw['kernel']}, {hw['arch']})",
        f"CPU           : {hw['cpu_model']}",
        f"Cores/Threads : {hw['physical_cores']} physical / {hw['logical_threads']} logical",
        f"RAM           : {hw['ram_total_mb']} MB total, {hw['ram_available_mb']} MB available",
        f"Swap          : {hw['swap_total_mb']} MB total, {hw['swap_free_mb']} MB free",
        f"Disk          : {hw['disk_free_gb']} GB free of {hw['disk_total_gb']} GB",
        f"Python        : {report['python']}",
        "-" * 60,
        f"Model         : {cfg['model']} (fallback: {cfg['fallback_model']})",
        f"Context/thread: num_ctx={cfg['num_ctx']}, num_thread={cfg['num_thread']}",
        f"Allowed roots : {', '.join(cfg['allowed_roots'])}",
        f"RAM guidance  : {report['model_guidance']}",
        "-" * 60,
    ]
    if oll["reachable"]:
        lines.append(f"Ollama        : reachable, version {oll['version']}")
        if oll["models"]:
            for m in oll["models"]:  # type: ignore[union-attr]
                lines.append(f"  - {m['name']}  {m['size_mb']} MB  {m['params']}  {m['quant']}")
        else:
            lines.append("  (no local models yet)")
        if oll["loaded"]:
            for proc in oll["loaded"]:  # type: ignore[union-attr]
                lines.append(
                    f"  process {proc['name']} (pid {proc['pid']}): {proc['rss_mb']} MB RSS"
                )
            lines.append(f"  Ollama stack total: {oll.get('rss_mb', 0)} MB RSS")
    else:
        lines.append("Ollama        : NOT reachable - run scripts/ollama_serve.sh")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect hardware and Ollama status")
    parser.add_argument("--json", type=Path, help="write the report to this path")
    args = parser.parse_args()

    get_settings().ensure_dirs()
    report = collect()
    print(render(report))

    target = args.json
    if target is None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        target = PROJECT_ROOT / "data" / "reports" / f"system-check-{stamp}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nJSON report: {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
