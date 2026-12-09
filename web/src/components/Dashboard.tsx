import type { Status } from "../types";
import type { Page } from "../App";
import { Badge, Card, Dot, Empty, formatMb, formatTime, statusTone } from "./ui";

export default function Dashboard(props: {
  status: Status | null;
  error?: string;
  onNavigate: (page: Page) => void;
  onRefresh: () => void;
}) {
  const { status } = props;
  if (!status) {
    return (
      <Card
        title="Engine"
        actions={
          <button className="ghost-button" onClick={props.onRefresh}>
            retry
          </button>
        }
      >
        {props.error ? (
          <>
            <p className="bad-text">The DevAI backend did not answer: {props.error}</p>
            <p className="hint">
              The interface stays mounted while the API is unreachable and retries on its own
              every 15 seconds.
            </p>
          </>
        ) : (
          <Empty>Contacting the local DevAI backend…</Empty>
        )}
      </Card>
    );
  }

  const { ollama, model, ram, project, agent } = status;
  const freePct = ram.total_mb ? Math.round((ram.available_mb / ram.total_mb) * 100) : 0;
  const usedPct = Math.max(0, Math.min(100, 100 - freePct));
  const modelInfo = (model.info ?? {}) as Record<string, unknown>;
  // /api/status sends a language -> file count map, not an array.
  const languages = Object.entries(project.languages ?? {});
  const frameworks = project.frameworks ?? [];
  const entryPoints = project.entry_points ?? [];
  const recentTasks = status.recent_tasks ?? [];
  const limits = status.limits ?? {};

  return (
    <div className="stack">
      <div className="stat-grid">
        <Card title="Ollama">
          <div className="stat-line">
            <Dot ok={ollama.running} />
            <strong>{ollama.running ? "connected" : "offline"}</strong>
          </div>
          <dl className="kv">
            <dt>host</dt>
            <dd>{ollama.host}</dd>
            <dt>version</dt>
            <dd>{ollama.version ?? "—"}</dd>
          </dl>
          {ollama.error && <p className="hint bad-text">{ollama.error}</p>}
        </Card>

        <Card title="Active model">
          <div className="stat-line">
            <strong className="gold">{model.name}</strong>
            <Badge tone={model.installed ? "ok" : "bad"}>
              {model.installed ? "installed" : "missing"}
            </Badge>
          </div>
          <dl className="kv">
            <dt>context</dt>
            <dd>{model.num_ctx} tokens</dd>
            <dt>threads</dt>
            <dd>{model.num_thread}</dd>
            <dt>peak RAM</dt>
            <dd>{modelInfo.ram_estimate_mb ? `${modelInfo.ram_estimate_mb} MB` : "—"}</dd>
            <dt>speed</dt>
            <dd>{modelInfo.tps ? `${modelInfo.tps} tok/s` : "—"}</dd>
          </dl>
        </Card>

        <Card title="Memory">
          <div className="stat-line">
            <strong>{ram.available_mb} MB</strong>
            <span className="muted">free of {formatMb(ram.total_mb)}</span>
          </div>
          <div className="meter" role="img" aria-label={`${usedPct}% of memory used`}>
            <span style={{ width: `${usedPct}%` }} />
          </div>
          <dl className="kv">
            <dt>used</dt>
            <dd>{usedPct}%</dd>
            <dt>swap</dt>
            <dd>
              {ram.swap_total_mb
                ? `${Math.round((1 - ram.swap_free_mb / ram.swap_total_mb) * 100)}% of ${formatMb(ram.swap_total_mb)}`
                : "none"}
            </dd>
            <dt>headroom rule</dt>
            <dd>≥ {limits.min_free_ram_mb ?? "—"} MB</dd>
          </dl>
        </Card>

        <Card title="Agent">
          <div className="stat-line">
            <Dot ok={agent.status !== "busy"} />
            <strong>{agent.status === "busy" ? "running a task" : "idle"}</strong>
          </div>
          <p className="hint">{agent.task || "No task in progress."}</p>
          <dl className="kv">
            <dt>repairs</dt>
            <dd>{limits.max_repairs ?? "—"}</dd>
            <dt>check timeout</dt>
            <dd>{limits.check_timeout ?? "—"}s</dd>
          </dl>
        </Card>
      </div>

      <Card
        title="Current project"
        actions={
          <button className="ghost-button" onClick={() => props.onNavigate("explorer")}>
            browse files
          </button>
        }
      >
        <div className="stat-line">
          <strong>{project.name}</strong>
          <code className="muted">{project.root}</code>
        </div>
        <p className="hint">{project.summary}</p>
        <div className="chips">
          {languages.map(([language, count]) => (
            <Badge key={language} tone="muted">
              {language} ({count})
            </Badge>
          ))}
          {frameworks.map((framework) => (
            <Badge key={framework} tone="gold">
              {framework}
            </Badge>
          ))}
        </div>
        {entryPoints.length > 0 && (
          <p className="hint">entry points: {entryPoints.join(", ")}</p>
        )}
      </Card>

      <Card
        title="Recent tasks"
        actions={
          <div className="row-actions">
            <button className="ghost-button" onClick={props.onRefresh}>
              refresh
            </button>
            <button className="ghost-button" onClick={() => props.onNavigate("history")}>
              all tasks
            </button>
          </div>
        }
      >
        {recentTasks.length === 0 ? (
          <Empty>No tasks yet. Start one from Chat.</Empty>
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th>task</th>
                <th>status</th>
                <th>files</th>
                <th>when</th>
              </tr>
            </thead>
            <tbody>
              {recentTasks.map((task) => (
                <tr key={task.id}>
                  <td className="truncate" title={task.task}>
                    {task.task}
                  </td>
                  <td>
                    <Badge tone={statusTone(task.status)}>{task.status}</Badge>
                  </td>
                  <td>{task.files_changed.length}</td>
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
