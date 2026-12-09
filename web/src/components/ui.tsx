import type { ReactNode } from "react";

export function Card(props: {
  title?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={`card ${props.className ?? ""}`}>
      {(props.title || props.actions) && (
        <header className="card-head">
          {props.title && <h2>{props.title}</h2>}
          {props.actions && <div className="card-actions">{props.actions}</div>}
        </header>
      )}
      <div className="card-body">{props.children}</div>
    </section>
  );
}

export function Badge(props: { tone?: "ok" | "warn" | "bad" | "gold" | "muted"; children: ReactNode }) {
  return <span className={`badge badge-${props.tone ?? "muted"}`}>{props.children}</span>;
}

export function Dot(props: { ok: boolean | null }) {
  const tone = props.ok === null ? "warn" : props.ok ? "ok" : "bad";
  return <span className={`dot dot-${tone}`} aria-hidden />;
}

export function Empty(props: { children: ReactNode }) {
  return <p className="empty">{props.children}</p>;
}

export function ErrorNote(props: { message: string; onDismiss?: () => void }) {
  if (!props.message) return null;
  return (
    <div className="error-note" role="alert">
      <span>{props.message}</span>
      {props.onDismiss && (
        <button className="link" onClick={props.onDismiss}>
          dismiss
        </button>
      )}
    </div>
  );
}

export function formatDuration(seconds: number): string {
  if (!seconds || seconds < 0) return "—";
  if (seconds < 60) return `${seconds.toFixed(seconds < 10 ? 1 : 0)}s`;
  const min = Math.floor(seconds / 60);
  return `${min}m ${Math.round(seconds % 60)}s`;
}

export function formatTime(epoch: number): string {
  if (!epoch) return "—";
  return new Date(epoch * 1000).toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function formatMb(mb: number | undefined): string {
  if (mb === undefined || mb === null || Number.isNaN(mb)) return "—";
  if (mb >= 1024) return `${(mb / 1024).toFixed(1)} GB`;
  return `${Math.round(mb)} MB`;
}

export function statusTone(status: string): "ok" | "warn" | "bad" | "muted" {
  switch (status) {
    case "done":
      return "ok";
    case "running":
    case "queued":
      return "warn";
    case "failed":
    case "denied":
    case "error":
      return "bad";
    default:
      return "muted";
  }
}

export function DiffView(props: { diff: string }) {
  if (!props.diff.trim()) return <Empty>No diff recorded for this task.</Empty>;
  const lines = props.diff.split("\n");
  return (
    <pre className="diff">
      {lines.map((line, index) => {
        let cls = "diff-line";
        if (line.startsWith("+++") || line.startsWith("---")) cls += " diff-meta";
        else if (line.startsWith("@@")) cls += " diff-hunk";
        else if (line.startsWith("+")) cls += " diff-add";
        else if (line.startsWith("-")) cls += " diff-del";
        return (
          <div key={index} className={cls}>
            {line || " "}
          </div>
        );
      })}
    </pre>
  );
}
