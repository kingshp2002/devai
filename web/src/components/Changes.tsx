import { useCallback, useEffect, useState } from "react";
import { api, post } from "../api";
import type { Approval, TaskDetail, TaskSummary } from "../types";
import {
  Badge,
  Card,
  DiffView,
  Empty,
  ErrorNote,
  formatDuration,
  statusTone,
} from "./ui";

export default function Changes(props: {
  taskId: string;
  onSelectTask: (id: string) => void;
  onRefreshStatus: () => void;
}) {
  const [tasks, setTasks] = useState<TaskSummary[]>([]);
  const [task, setTask] = useState<TaskDetail | null>(null);
  const [approvals, setApprovals] = useState<Approval[]>([]);
  const [checkpoints, setCheckpoints] = useState<Record<string, any>[]>([]);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  const loadTasks = useCallback(async () => {
    const result = await api<{ tasks: TaskSummary[] }>("/api/tasks?limit=40");
    setTasks(result.tasks);
    return result.tasks;
  }, []);

  useEffect(() => {
    void loadTasks()
      .then((list) => {
        if (!props.taskId && list.length > 0) props.onSelectTask(list[0].id);
      })
      .catch((caught) => setError(caught instanceof Error ? caught.message : "cannot load tasks"));
    void api<{ checkpoints: Record<string, any>[] }>("/api/checkpoints")
      .then((result) => setCheckpoints(result.checkpoints))
      .catch(() => undefined);
    // load once; task selection is handled by the taskId effect below
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    let timer: number | undefined;
    if (!props.taskId) {
      setTask(null);
      return;
    }
    const load = async () => {
      try {
        const detail = await api<TaskDetail>(`/api/tasks/${props.taskId}`);
        setTask(detail);
        if (detail.status === "queued" || detail.status === "running") {
          timer = window.setTimeout(load, 1500);
        }
      } catch (caught) {
        setError(caught instanceof Error ? caught.message : "cannot load task");
      }
    };
    void load();
    return () => {
      if (timer) window.clearTimeout(timer);
    };
  }, [props.taskId]);

  const refreshApprovals = useCallback(async () => {
    try {
      const result = await api<{ approvals: Approval[] }>("/api/approvals");
      setApprovals(result.approvals);
    } catch {
      /* ignore */
    }
  }, []);

  useEffect(() => {
    void refreshApprovals();
    const timer = window.setInterval(() => void refreshApprovals(), 2000);
    return () => window.clearInterval(timer);
  }, [refreshApprovals]);

  const decide = async (approval: Approval, approve: boolean) => {
    setBusy(true);
    try {
      await post(`/api/approvals/${approval.id}`, { approve });
      await refreshApprovals();
      props.onRefreshStatus();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "approval failed");
    } finally {
      setBusy(false);
    }
  };

  const rollback = async () => {
    if (!task) return;
    setBusy(true);
    setNotice("");
    try {
      const result = await api<{ restored: string[]; checkpoint: string }>(
        `/api/tasks/${task.id}/rollback`,
        { method: "POST", body: JSON.stringify({}) },
      );
      setNotice(`restored ${result.restored.length} file(s) from ${result.checkpoint}`);
      const detail = await api<TaskDetail>(`/api/tasks/${task.id}`);
      setTask(detail);
      props.onRefreshStatus();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "rollback failed");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="stack">
      <ErrorNote message={error} onDismiss={() => setError("")} />
      {notice && (
        <div className="notice">
          {notice}
          <button className="link" onClick={() => setNotice("")}>
            dismiss
          </button>
        </div>
      )}

      <Card title="Pending approvals">
        {approvals.length === 0 ? (
          <Empty>No operation is waiting for consent. WRITE and EXEC always ask first.</Empty>
        ) : (
          approvals.map((approval) => (
            <div key={approval.id} className="approval-row">
              <div className="approval-body">
                <div className="approval-meta">
                  <Badge tone="gold">{approval.permission.toUpperCase()}</Badge>
                  <code>{approval.action}</code>
                  {approval.path && <span className="muted">{approval.path}</span>}
                </div>
                <pre className="approval-detail">{approval.detail}</pre>
              </div>
              <div className="approval-actions">
                <button className="primary" disabled={busy} onClick={() => void decide(approval, true)}>
                  Approve
                </button>
                <button className="danger" disabled={busy} onClick={() => void decide(approval, false)}>
                  Reject
                </button>
              </div>
            </div>
          ))
        )}
      </Card>

      <div className="explorer">
        <div className="column">
          <Card title="Tasks">
            {tasks.length === 0 ? (
              <Empty>No completed tasks yet.</Empty>
            ) : (
              <ul className="task-list">
                {tasks.map((item) => (
                  <li key={item.id}>
                    <button
                      className={`task-row ${props.taskId === item.id ? "current" : ""}`}
                      onClick={() => props.onSelectTask(item.id)}
                    >
                      <span className="truncate">{item.task}</span>
                      <Badge tone={statusTone(item.status)}>{item.status}</Badge>
                      <span className="muted">{formatDuration(item.seconds)}</span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </Card>

          <Card title="Checkpoints">
            {checkpoints.length === 0 ? (
              <Empty>No snapshots yet.</Empty>
            ) : (
              <ul className="plain-list">
                {checkpoints.slice(0, 8).map((checkpoint) => (
                  <li key={String(checkpoint.id)}>
                    <code>{String(checkpoint.id).slice(0, 12)}</code>
                    <span className="muted">
                      {checkpoint.files ? `${(checkpoint.files as string[]).length} files` : ""}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </Card>
        </div>

        <div className="column">
          {!task ? (
            <Card title="Change">
              <Empty>Select a task to inspect its diff and verification.</Empty>
            </Card>
          ) : (
            <>
              <Card
                title={task.task}
                actions={
                  <div className="row-actions">
                    <Badge tone={statusTone(task.status)}>{task.status}</Badge>
                    {task.dry_run && <Badge tone="muted">dry run</Badge>}
                    {task.checkpoint && (
                      <button className="ghost-button" onClick={() => void rollback()} disabled={busy}>
                        roll back
                      </button>
                    )}
                  </div>
                }
              >
                <dl className="kv wide">
                  <dt>files changed</dt>
                  <dd>{task.files_changed.length ? task.files_changed.join(", ") : "none"}</dd>
                  <dt>duration</dt>
                  <dd>{formatDuration(task.finished - task.started)}</dd>
                  <dt>snapshot</dt>
                  <dd>{task.checkpoint || "—"}</dd>
                  <dt>verified</dt>
                  <dd>
                    {task.report?.ok === true ? (
                      <Badge tone="ok">checks passed</Badge>
                    ) : task.status === "done" ? (
                      <Badge tone="warn">not verified</Badge>
                    ) : (
                      <Badge tone="muted">—</Badge>
                    )}
                  </dd>
                </dl>
                {task.error && <p className="bad-text">{task.error}</p>}
                {task.answer && <p className="hint pre-wrap">{task.answer}</p>}
              </Card>

              <Card title="Verification">
                {task.checks.length === 0 ? (
                  <Empty>No checks were run for this task.</Empty>
                ) : (
                  <table className="table">
                    <thead>
                      <tr>
                        <th>check</th>
                        <th>status</th>
                      </tr>
                    </thead>
                    <tbody>
                      {task.checks.map((check, index) => (
                        <tr key={index}>
                          <td>{check.name ?? "check"}</td>
                          <td>
                            <Badge tone={check.status === "pass" ? "ok" : "bad"}>
                              {check.status ?? "?"}
                            </Badge>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </Card>

              <Card title="Diff">
                <DiffView diff={task.diff} />
              </Card>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
