import { useCallback, useEffect, useRef, useState } from "react";
import { api, post } from "./api";
import type { Approval, Status } from "./types";
import Dashboard from "./components/Dashboard";
import Chat from "./components/Chat";
import Explorer from "./components/Explorer";
import Changes from "./components/Changes";
import History from "./components/History";
import SettingsPage from "./components/SettingsPage";
import ErrorBoundary from "./components/ErrorBoundary";
import { ErrorNote } from "./components/ui";

export type Page = "dashboard" | "chat" | "explorer" | "changes" | "history" | "settings";

const PAGES: { id: Page; label: string; hint: string }[] = [
  { id: "dashboard", label: "Dashboard", hint: "engine status" },
  { id: "chat", label: "Chat", hint: "ask or run a task" },
  { id: "explorer", label: "Project", hint: "files and search" },
  { id: "changes", label: "Changes", hint: "diffs and approvals" },
  { id: "history", label: "History", hint: "past tasks" },
  { id: "settings", label: "Settings", hint: "limits and model" },
];

export default function App() {
  const [page, setPage] = useState<Page>("dashboard");
  const [status, setStatus] = useState<Status | null>(null);
  const [statusError, setStatusError] = useState("");
  const [approvals, setApprovals] = useState<Approval[]>([]);
  const [activeTask, setActiveTask] = useState("");
  const [navOpen, setNavOpen] = useState(false);
  const [deciding, setDeciding] = useState(false);
  const mounted = useRef(true);

  const refresh = useCallback(async () => {
    try {
      const next = await api<Status>("/api/status");
      if (!mounted.current) return;
      setStatus(next);
      setStatusError("");
    } catch (error) {
      if (!mounted.current) return;
      setStatusError(error instanceof Error ? error.message : "backend unavailable");
    }
  }, []);

  const refreshApprovals = useCallback(async () => {
    try {
      const result = await api<{ approvals: Approval[] }>("/api/approvals");
      if (mounted.current) setApprovals(result.approvals);
    } catch {
      /* the banner simply stays empty while the backend restarts */
    }
  }, []);

  useEffect(() => {
    mounted.current = true;
    void refresh();
    void refreshApprovals();
    const slow = window.setInterval(() => void refresh(), 15000);
    const fast = window.setInterval(() => void refreshApprovals(), 2000);
    return () => {
      mounted.current = false;
      window.clearInterval(slow);
      window.clearInterval(fast);
    };
  }, [refresh, refreshApprovals]);

  const decide = async (approval: Approval, approve: boolean) => {
    setDeciding(true);
    try {
      await post(`/api/approvals/${approval.id}`, { approve });
      await refreshApprovals();
    } catch (error) {
      setStatusError(error instanceof Error ? error.message : "approval failed");
    } finally {
      setDeciding(false);
    }
  };

  const navigate = (next: Page) => {
    setPage(next);
    setNavOpen(false);
  };

  const projectName = status?.project?.name ?? "no project";
  const ollamaOk = status ? status.ollama.running : null;

  return (
    <div className="shell">
      <aside className={`sidebar ${navOpen ? "open" : ""}`}>
        <div className="brand">
          <span className="brand-mark">◈</span>
          <div>
            <strong>DevAI</strong>
            <small>local coding engine</small>
          </div>
        </div>
        <nav>
          {PAGES.map((item) => (
            <button
              key={item.id}
              className={`nav-item ${page === item.id ? "active" : ""}`}
              onClick={() => navigate(item.id)}
            >
              <span>{item.label}</span>
              <small>{item.hint}</small>
              {item.id === "changes" && approvals.length > 0 && (
                <span className="nav-count">{approvals.length}</span>
              )}
            </button>
          ))}
        </nav>
        <div className="sidebar-foot">
          <button className="project-chip" onClick={() => navigate("explorer")}>
            <small>project</small>
            <span title={status?.project?.root}>{projectName}</span>
          </button>
          <div className="engine-line">
            <span className={`dot dot-${ollamaOk === null ? "warn" : ollamaOk ? "ok" : "bad"}`} />
            <span>
              {status?.model?.name ?? "—"} · {ollamaOk ? "ollama ready" : "offline"}
            </span>
          </div>
        </div>
      </aside>

      <div className="main">
        <header className="topbar">
          <button className="icon-button" onClick={() => setNavOpen((open) => !open)} aria-label="toggle navigation">
            ☰
          </button>
          <div className="topbar-title">
            <h1>{PAGES.find((item) => item.id === page)?.label}</h1>
            {status && (
              <span className="muted">
                {status.agent.status === "busy" ? `running: ${status.agent.task}` : "agent idle"}
              </span>
            )}
          </div>
          <div className="topbar-meta">
            <span className="muted">{status ? `${status.ram.available_mb} MB free` : ""}</span>
            <button className="ghost-button" onClick={() => void refresh()}>
              refresh
            </button>
          </div>
        </header>

        <main className="content">
          <ErrorNote message={statusError} onDismiss={() => setStatusError("")} />

          {approvals.length > 0 && (
            <div className="approval-banner">
              <div className="approval-banner-head">
                <strong>Approval required</strong>
                <span className="muted">
                  the agent is waiting before it touches your project
                </span>
              </div>
              {approvals.map((approval) => (
                <div key={approval.id} className="approval-row">
                  <div className="approval-body">
                    <div className="approval-meta">
                      <span className="badge badge-gold">{approval.permission.toUpperCase()}</span>
                      <code>{approval.action}</code>
                      {approval.path && <span className="muted">{approval.path}</span>}
                    </div>
                    <pre className="approval-detail">{approval.detail}</pre>
                  </div>
                  <div className="approval-actions">
                    <button
                      className="primary"
                      disabled={deciding}
                      onClick={() => void decide(approval, true)}
                    >
                      Approve
                    </button>
                    <button
                      className="danger"
                      disabled={deciding}
                      onClick={() => void decide(approval, false)}
                    >
                      Reject
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}

          <ErrorBoundary
            resetKey={page}
            title={`${PAGES.find((item) => item.id === page)?.label ?? "This page"} failed to render`}
          >
            {page === "dashboard" && (
              <Dashboard
                status={status}
                error={statusError}
                onNavigate={navigate}
                onRefresh={() => void refresh()}
              />
            )}
            {page === "chat" && (
              <Chat
                onTaskStarted={(id) => {
                  setActiveTask(id);
                  void refresh();
                }}
                onOpenChanges={() => navigate("changes")}
              />
            )}
            {page === "explorer" && (
              <Explorer
                projectRoot={status?.project?.root ?? ""}
                onProjectChanged={() => void refresh()}
              />
            )}
            {page === "changes" && (
              <Changes
                taskId={activeTask}
                onSelectTask={setActiveTask}
                onRefreshStatus={() => void refresh()}
              />
            )}
            {page === "history" && (
              <History
                onSelectTask={(id) => {
                  setActiveTask(id);
                  navigate("changes");
                }}
              />
            )}
            {page === "settings" && (
              <SettingsPage status={status} onChanged={() => void refresh()} />
            )}
          </ErrorBoundary>
        </main>
      </div>
    </div>
  );
}
