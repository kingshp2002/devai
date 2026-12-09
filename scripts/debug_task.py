"""Debug one benchmark task: print the workflow steps live (Phase 13 tuning)."""

from __future__ import annotations

import sys

sys.path.insert(0, "scripts")

import benchmark_coding as B  # noqa: E402

from devai.agent.workflow import CodingWorkflow  # noqa: E402
from devai.llm.ollama_client import OllamaClient  # noqa: E402


def main(key: str) -> int:
    task = next(item for item in B.TASKS if item.key == key)
    baseline = B.build_baseline(B.BENCH_ROOT / "debug" / "baseline")
    project = B.clone_baseline(baseline, B.BENCH_ROOT / "debug" / key)
    if task.setup is not None:
        task.setup(project)
    client = OllamaClient(B.Settings(model="qwen2.5-coder:0.5b"))
    raw_chat = client.chat

    def chat(*args, **kwargs):
        result = raw_chat(*args, **kwargs)
        print("\n>>> REPLY:", result.text[:1500])
        return result

    client.chat = chat  # type: ignore[method-assign]
    context, retriever = B.make_context(
        project,
        model="qwen2.5-coder:0.5b",
        client=client,
        data_dir=B.BENCH_ROOT / "debug" / f"data-{key}",
    )
    workflow = CodingWorkflow(
        client,
        context,
        retriever=retriever,
        settings=context.settings,
        model="qwen2.5-coder:0.5b",
        max_repairs=1,
        keep_failed=True,
        printer=lambda text: print(text[-4000:]),
    )
    report = workflow.run(task.prompt)
    print("=" * 70)
    print(report.as_text())
    for step in report.steps:
        print(f"--- {step.name} [{step.status}]")
        print(step.detail[:1500])
    for check in report.checks:
        if check["status"] == "fail":
            print(f"### CHECK FAIL {check['name']}")
            print(check["detail"][:1500])
    print("DETAIL:", task.verify(report.answer, project))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
