import { useEffect, useRef, useState } from "react";
import { api, post, streamSSE, watchTask } from "../api";
import type { StreamEvent, TaskDetail } from "../types";
import { Badge, Card, ErrorNote, Empty, formatDuration, statusTone } from "./ui";

type Mode = "ask" | "task";

function describe(event: StreamEvent): string {
  const payload = (event.payload ?? {}) as Record<string, any>;
  switch (event.kind) {
    case "start":
      return "agent started";
    case "context":
      return `context gathered${payload.files ? ` (${payload.files.length} files)` : ""}`;
    case "plan":
      return "plan received";
    case "diff":
      return `diff prepared${payload.files_changed ? `: ${payload.files_changed.join(", ")}` : ""}`;
    case "approval-request":
      return `waiting for ${String(payload.permission ?? "approval").toUpperCase()} approval`;
    case "approval-resolved":
      return payload.approved ? "approval granted" : "approval refused";
    case "step":
      return String(payload.message ?? payload.detail ?? "step");
    case "check":
      return `check ${payload.name ?? ""}: ${payload.status ?? ""}`.trim();
    case "done":
      return `finished: ${payload.status ?? "done"}`;
    case "migration-proposal":
      return "migration proposal ready";
    case "error":
      return `error: ${payload.error ?? payload.message ?? "unknown"}`;
    default:
      return event.kind;
  }
}

export default function Chat(props: {
  onTaskStarted: (id: string) => void;
  onOpenChanges: () => void;
}) {
  const [mode, setMode] = useState<Mode>("ask");
  const [input, setInput] = useState("");
  const [messages, setMessages] = useState<{ role: string; content: string }[]>([]);
  const [streaming, setStreaming] = useState(false);
  const [conversationId, setConversationId] = useState<number | undefined>();
  const [error, setError] = useState("");
  const [taskId, setTaskId] = useState("");
  const [events, setEvents] = useState<string[]>([]);
  const [task, setTask] = useState<TaskDetail | null>(null);
  const [taskRunning, setTaskRunning] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  const stopWatch = useRef<(() => void) | null>(null);
  const pollTimer = useRef<number | undefined>(undefined);
  const bottom = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    bottom.current?.scrollIntoView({ block: "end" });
  }, [messages, events]);

  useEffect(
    () => () => {
      stopWatch.current?.();
      if (pollTimer.current) window.clearTimeout(pollTimer.current);
    },
    [],
  );

  const sendAsk = async (text: string) => {
    setError("");
    setStreaming(true);
    setMessages((prev) => [...prev, { role: "user", content: text }, { role: "assistant", content: "" }]);
    const controller = new AbortController();
    abortRef.current = controller;
    try {
      await streamSSE(
        "/api/chat/stream",
        { message: text, conversation_id: conversationId },
        (event) => {
          if (event.kind === "token" && event.text) {
            setMessages((prev) => {
              const next = [...prev];
              const last = next[next.length - 1];
              next[next.length - 1] = { ...last, content: last.content + event.text };
              return next;
            });
          } else if (event.kind === "done") {
            if (event.conversation_id) setConversationId(event.conversation_id);
          } else if (event.kind === "error") {
            setError(event.error ?? "the model returned an error");
          }
        },
        controller.signal,
      );
    } catch (caught) {
      if ((caught as Error).name !== "AbortError") {
        setError(caught instanceof Error ? caught.message : "chat failed");
      }
    } finally {
      setStreaming(false);
      abortRef.current = null;
    }
  };

  const sendTask = async (text: string) => {
    setError("");
    setEvents(["submitting task…"]);
    setTask(null);
    setTaskRunning(true);
    try {
      const started = await post<TaskDetail>("/api/tasks", { task: text });
      setTaskId(started.id);
      props.onTaskStarted(started.id);
      stopWatch.current?.();
      if (pollTimer.current) window.clearTimeout(pollTimer.current);
      stopWatch.current = watchTask(
        started.id,
        (event) => setEvents((prev) => [...prev, describe(event)]),
        () => {
          // The live stream can end before the run does (long approval wait or
          // a dropped connection). Poll until the task reaches a final state.
          const poll = async (): Promise<void> => {
            try {
              const detail = await api<TaskDetail>(`/api/tasks/${started.id}`);
              setTask(detail);
              if (detail.status === "queued" || detail.status === "running") {
                pollTimer.current = window.setTimeout(() => void poll(), 2000);
                return;
              }
              setTaskRunning(false);
            } catch (caught) {
              setTaskRunning(false);
              setError(
                caught instanceof Error
                  ? `live updates stopped and the final task state could not be loaded: ${caught.message}`
                  : "live updates stopped and the final task state could not be loaded",
              );
            }
          };
          void poll();
        },
      );
    } catch (caught) {
      setTaskRunning(false);
      setError(caught instanceof Error ? caught.message : "could not start the task");
    }
  };

  const submit = () => {
    const text = input.trim();
    if (!text || streaming || taskRunning) return;
    setInput("");
    if (mode === "ask") void sendAsk(text);
    else void sendTask(text);
  };

  const busy = streaming || taskRunning;

  return (
    <div className="stack chat-layout">
      <Card
        title="Chat"
        actions={
          <div className="segmented">
            <button
              className={mode === "ask" ? "active" : ""}
              onClick={() => setMode("ask")}
              disabled={busy}
            >
              Ask
            </button>
            <button
              className={mode === "task" ? "active" : ""}
              onClick={() => setMode("task")}
              disabled={busy}
            >
              Coding task
            </button>
          </div>
        }
      >
        <p className="hint">
          {mode === "ask"
            ? "Questions are answered by the local model with project context. Streaming tokens appear as they arrive."
            : "Coding tasks run the real agent: plan → diff → approval → apply → verify. Nothing is written without your approval."}
        </p>

        <ErrorNote message={error} onDismiss={() => setError("")} />

        {mode === "ask" ? (
          <div className="messages">
            {messages.length === 0 && <Empty>Ask about the selected project or the engine.</Empty>}
            {messages.map((message, index) => (
              <div key={index} className={`message message-${message.role}`}>
                <div className="message-role">{message.role}</div>
                <div className="message-body">
                  {message.content || (streaming && index === messages.length - 1 ? "…" : "")}
                </div>
              </div>
            ))}
            <div ref={bottom} />
          </div>
        ) : (
          <div className="messages">
            {events.length === 0 && <Empty>Describe a change, e.g. “add a --version flag to the CLI”.</Empty>}
            <ol className="event-log">
              {events.map((line, index) => (
                <li key={index}>{line}</li>
              ))}
            </ol>
            {task && (
              <div className="task-summary">
                <div className="stat-line">
                  <Badge tone={statusTone(task.status)}>{task.status}</Badge>
                  <span className="muted">
                    {task.files_changed.length} file(s) ·{" "}
                    {formatDuration(task.finished - task.started)}
                  </span>
                  <button className="link" onClick={props.onOpenChanges}>
                    open diff
                  </button>
                </div>
                {task.error && <p className="bad-text">{task.error}</p>}
                {task.answer && <p className="hint">{task.answer}</p>}
              </div>
            )}
            {taskId && taskRunning && (
              <p className="hint">Approvals appear at the top of the page; the run continues automatically.</p>
            )}
            <div ref={bottom} />
          </div>
        )}

        <form
          className="composer"
          onSubmit={(event) => {
            event.preventDefault();
            submit();
          }}
        >
          <textarea
            value={input}
            onChange={(event) => setInput(event.target.value)}
            placeholder={mode === "ask" ? "Ask the local model…" : "Describe the coding task…"}
            rows={3}
            onKeyDown={(event) => {
              if (event.key === "Enter" && !event.shiftKey) {
                event.preventDefault();
                submit();
              }
            }}
          />
          <div className="composer-actions">
            <span className="muted">Enter to send · Shift+Enter for a new line</span>
            {streaming && (
              <button type="button" className="ghost-button" onClick={() => abortRef.current?.abort()}>
                stop
              </button>
            )}
            {mode === "ask" && messages.length > 0 && !streaming && (
              <button
                type="button"
                className="ghost-button"
                onClick={() => {
                  setMessages([]);
                  setConversationId(undefined);
                }}
              >
                new conversation
              </button>
            )}
            <button className="primary" type="submit" disabled={busy || !input.trim()}>
              {busy ? "working…" : mode === "ask" ? "Send" : "Run task"}
            </button>
          </div>
        </form>
      </Card>
    </div>
  );
}
