#!/usr/bin/env python3
"""Phase 1 / step 2: measure model quality-relevant speed, latency and RAM.

For each model it:
  1. pulls the model if missing,
  2. unloads everything, records baseline free RAM,
  3. samples peak RSS of the Ollama processes while generating,
  4. runs a fixed set of real coding tasks and records TTFT / tokens-per-second,
  5. unloads the model again and writes a JSON + Markdown report.

Usage:
    .venv/bin/python scripts/benchmark_models.py \
        --models qwen2.5-coder:0.5b qwen2.5-coder:1.5b --runs 2
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from devai.config import get_settings  # noqa: E402
from devai.llm import ChatMessage, OllamaClient, OllamaError  # noqa: E402
from devai.logging_setup import setup_logging  # noqa: E402
from devai.utils.hardware import (  # noqa: E402
    HardwareSnapshot,
    available_ram_mb,
    ollama_rss_mb,
)

# Fixed, representative tasks. Same prompt per model => comparable numbers.
TASKS: list[dict[str, str]] = [
    {
        "id": "python-function",
        "prompt": (
            "Write a Python function `chunk_text(text, size, overlap)` that splits a "
            "string into overlapping chunks. Include type hints and a docstring. "
            "Return only the code."
        ),
    },
    {
        "id": "django-view",
        "prompt": (
            "Write a Django 5 class-based ListView for a `Post` model that only shows "
            "published posts, paginates 20 per page, and selects related authors to "
            "avoid N+1 queries. Return only the code."
        ),
    },
    {
        "id": "bug-fix",
        "prompt": (
            "This Python code is slow because it opens the file inside the loop. "
            "Rewrite it correctly and explain the fix in one sentence:\n\n"
            "def load(paths):\n    out = []\n    for p in paths:\n"
            "        with open(p) as f:\n            out.append(f.read())\n    return out"
        ),
    },
]

SYSTEM_PROMPT = "You are a concise senior Python engineer. Answer with code and terse notes."


class RamSampler(threading.Thread):
    """Polls the whole Ollama stack (server + runner) and keeps the peak RSS."""

    def __init__(self, interval: float = 0.2) -> None:
        super().__init__(daemon=True)
        self.interval = interval
        self.peak_mb = 0.0
        self._stop_event = threading.Event()

    def run(self) -> None:
        while not self._stop_event.is_set():
            self.peak_mb = max(self.peak_mb, ollama_rss_mb())
            self._stop_event.wait(self.interval)

    def stop(self) -> None:
        self._stop_event.set()
        self.join(timeout=5.0)


@dataclass
class RunResult:
    task_id: str
    ttft_s: float
    tokens: int
    tps: float
    wall_s: float
    chars: int


@dataclass
class ModelReport:
    model: str
    disk_size_mb: float
    params: str
    quant: str
    free_ram_before_mb: int
    peak_ollama_rss_mb: float
    load_seconds: float
    runs: list[RunResult] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def mean_tps(self) -> float:
        values = [r.tps for r in self.runs]
        return round(statistics.mean(values), 2) if values else 0.0

    @property
    def mean_ttft(self) -> float:
        values = [r.ttft_s for r in self.runs]
        return round(statistics.mean(values), 2) if values else 0.0


def benchmark_model(
    client: OllamaClient,
    model: str,
    *,
    runs: int,
    num_ctx: int,
    num_thread: int,
    max_tokens: int,
    pull: bool,
    think_timeout: float = 300.0,
) -> ModelReport:
    available = client.model_names()
    if model not in available:
        if not pull:
            raise OllamaError(f"{model} is not installed locally (use --pull)")
        print(f"  pulling {model} ...", flush=True)
        client.pull(model, progress=lambda line: print(f"    {line}", end="\r", flush=True))
        print()

    details = next((m for m in client.list_models() if m.get("name") == model), {})
    det = details.get("details") or {}
    report = ModelReport(
        model=model,
        disk_size_mb=round(int(details.get("size", 0)) / (1024 * 1024), 1),
        params=str(det.get("parameter_size", "?")),
        quant=str(det.get("quantization_level", "?")),
        free_ram_before_mb=0,
        peak_ollama_rss_mb=0.0,
        load_seconds=0.0,
    )

    # Clean slate: nothing else should hold RAM while we measure.
    client.unload(model)
    time.sleep(2.0)
    report.free_ram_before_mb = available_ram_mb()

    options = {"num_ctx": num_ctx, "num_thread": num_thread, "num_predict": max_tokens}
    sampler = RamSampler()
    sampler.start()
    try:
        print(f"  warm-up ({model}) ...", flush=True)
        warm = client.chat(
            [ChatMessage("user", "Say OK.")],
            model=model,
            options={**options, "num_predict": 8},
        )
        report.load_seconds = round(warm.load_seconds, 2)

        for task in TASKS:
            for attempt in range(runs):
                messages = [
                    ChatMessage("system", SYSTEM_PROMPT),
                    ChatMessage("user", task["prompt"]),
                ]
                try:
                    result = client.chat(messages, model=model, options=options)
                except OllamaError as exc:
                    report.errors.append(f"{task['id']}#{attempt + 1}: {exc}")
                    print(f"  ! {task['id']} failed: {exc}", flush=True)
                    continue
                report.runs.append(
                    RunResult(
                        task_id=task["id"],
                        ttft_s=round(result.ttft_seconds or 0.0, 2),
                        tokens=result.completion_tokens,
                        tps=round(result.tokens_per_second, 2),
                        wall_s=round(result.wall_seconds, 2),
                        chars=len(result.text),
                    )
                )
                print(
                    f"  {task['id']}#{attempt + 1}: {result.completion_tokens} tok, "
                    f"{report.runs[-1].tps} tok/s, ttft {report.runs[-1].ttft_s}s, "
                    f"wall {report.runs[-1].wall_s}s",
                    flush=True,
                )
    finally:
        sampler.stop()
        report.peak_ollama_rss_mb = round(sampler.peak_mb, 1)
        client.unload(model)

    return report


def to_markdown(
    reports: list[ModelReport], snapshot: HardwareSnapshot, cfg: dict[str, object]
) -> str:
    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        f"# DevAI - Phase 1 model benchmark ({stamp})",
        "",
        "Machine: "
        f"{snapshot.cpu_model} / {snapshot.physical_cores}C-{snapshot.logical_threads}T / "
        f"{snapshot.ram_total_mb} MB RAM ({snapshot.ram_available_mb} MB free at start) / "
        f"swap {snapshot.swap_total_mb} MB",
        "",
        f"Settings: num_ctx={cfg['num_ctx']}, num_thread={cfg['num_thread']}, "
        f"num_predict={cfg['max_tokens']}",
        "",
        "| Model | Disk | Load | Peak RSS | Free RAM before | Mean tok/s | Mean TTFT |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in reports:
        lines.append(
            f"| {r.model} | {r.disk_size_mb} MB | {r.load_seconds}s | {r.peak_ollama_rss_mb} MB | "
            f"{r.free_ram_before_mb} MB | {r.mean_tps} | {r.mean_ttft}s |"
        )

    for r in reports:
        lines += [
            "",
            f"## {r.model}",
            "",
            "| task | tokens | tok/s | ttft | wall |",
            "|---|---|---|---|---|",
        ]
        for run in r.runs:
            lines.append(
                f"| {run.task_id} | {run.tokens} | {run.tps} | {run.ttft_s}s | {run.wall_s}s |"
            )
        if r.errors:
            lines += ["", "Errors:"] + [f"- {e}" for e in r.errors]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Benchmark local Ollama models")
    parser.add_argument("--models", nargs="+", default=None)
    parser.add_argument("--runs", type=int, default=2)
    parser.add_argument("--max-tokens", type=int, default=256)
    parser.add_argument("--num-ctx", type=int, default=None)
    parser.add_argument("--num-thread", type=int, default=None)
    parser.add_argument("--pull", action="store_true", help="download missing models")
    parser.add_argument("--out-dir", type=Path, default=None)
    args = parser.parse_args()

    settings = get_settings()
    settings.ensure_dirs()
    setup_logging(settings.log_level, settings.data_path / "logs")

    num_ctx = args.num_ctx or settings.num_ctx
    num_thread = args.num_thread or settings.num_thread
    models = args.models or [settings.model]

    client = OllamaClient(settings)
    try:
        print(f"Ollama {client.version()} at {settings.ollama_host}")
    except OllamaError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    snapshot = HardwareSnapshot.capture(settings.data_path)
    cfg = {"num_ctx": num_ctx, "num_thread": num_thread, "max_tokens": args.max_tokens}

    reports: list[ModelReport] = []
    try:
        for model in models:
            print(f"\n=== {model} ===")
            reports.append(
                benchmark_model(
                    client,
                    model,
                    runs=max(1, args.runs),
                    num_ctx=num_ctx,
                    num_thread=num_thread,
                    max_tokens=args.max_tokens,
                    pull=args.pull,
                )
            )
    finally:
        client.close()

    out_dir = args.out_dir or settings.data_path / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    payload = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "hardware": snapshot.to_dict(),
        "config": cfg,
        "reports": [asdict(r) for r in reports],
    }
    json_path = out_dir / f"benchmark-{stamp}.json"
    md_path = out_dir / f"benchmark-{stamp}.md"
    json_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    markdown = to_markdown(reports, snapshot, cfg)
    md_path.write_text(markdown, encoding="utf-8")

    print("\n" + markdown)
    print(f"JSON: {json_path}\nMarkdown: {md_path}")
    return 0 if all(r.runs for r in reports) else 1


if __name__ == "__main__":
    raise SystemExit(main())
