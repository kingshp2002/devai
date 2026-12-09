import { useEffect, useState } from "react";
import { api } from "../api";
import type { TaskSummary } from "../types";
import { Badge, Card, Empty, ErrorNote, formatDuration, formatTime, statusTone } from "./ui";

export default function History(props: { onSelectTask: (id: string) => void }) {
  const [tasks, setTasks] = useState<TaskSummary[]>([]);
  const [filter, setFilter] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    api<{ tasks: TaskSummary[] }>("/api/tasks?limit=200")
      .then((result) => setTasks(result.tasks))
      .catch((caught) =>
        setError(caught instanceof Error ? caught.message : "cannot load task history"),
      );
  }, []);

  const visible = tasks.filter((task) =>
    `${task.task} ${task.status} ${task.files_changed.join(" ")}`
      .toLowerCase()
      .includes(filter.trim().toLowerCase()),
  );

  return (
    <div className="stack">
      <ErrorNote message={error} onDismiss={() => setError("")} />
      <Card
        title="Task history"
        actions={
          <input
            className="filter"
            value={filter}
            onChange={(event) => setFilter(event.target.value)}
            placeholder="filter…"
          />
        }
      >
        {visible.length === 0 ? (
          <Empty>{tasks.length === 0 ? "No tasks have run yet." : "Nothing matches that filter."}</Empty>
        ) : (
          <table className="table clickable">
            <thead>
              <tr>
                <th>task</th>
                <th>status</th>
                <th>duration</th>
                <th>files</th>
                <th>verified</th>
                <th>tokens</th>
                <th>finished</th>
              </tr>
            </thead>
            <tbody>
              {visible.map((task) => (
                <tr key={task.id} onClick={() => props.onSelectTask(task.id)}>
                  <td className="truncate" title={task.task}>
                    {task.task}
                    {task.rolled_back && (
                      <span className="muted"> · rolled back</span>
                    )}
                  </td>
                  <td>
                    <Badge tone={statusTone(task.status)}>{task.status}</Badge>
                  </td>
                  <td>{formatDuration(task.seconds)}</td>
                  <td className="truncate" title={task.files_changed.join(", ")}>
                    {task.files_changed.length ? task.files_changed.join(", ") : "—"}
                  </td>
                  <td>
                    {task.verified ? (
                      <Badge tone="ok">verified</Badge>
                    ) : task.status === "done" ? (
                      <Badge tone="warn">unverified</Badge>
                    ) : (
                      <span className="muted">—</span>
                    )}
                  </td>
                  <td className="muted">
                    {task.prompt_tokens + task.completion_tokens || "—"}
                  </td>
                  <td className="muted">{formatTime(task.finished || task.started)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
    </div>
  );
}
