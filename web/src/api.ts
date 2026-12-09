import type { StreamEvent } from "./types";

export class ApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

async function parseError(response: Response): Promise<ApiError> {
  let message = `${response.status} ${response.statusText}`;
  try {
    const body = await response.json();
    if (body && typeof body.error === "string") message = body.error;
  } catch {
    /* not JSON */
  }
  return new ApiError(message, response.status);
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: init?.body ? { "Content-Type": "application/json" } : undefined,
    cache: "no-store",
  });
  if (!response.ok) throw await parseError(response);
  return (await response.json()) as T;
}

export function post<T>(path: string, body: unknown): Promise<T> {
  return api<T>(path, { method: "POST", body: JSON.stringify(body ?? {}) });
}

/** Read a `text/event-stream` response and hand each JSON event to `onEvent`. */
export async function streamSSE(
  path: string,
  body: unknown,
  onEvent: (event: StreamEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
  if (!response.ok) throw await parseError(response);
  if (!response.body) throw new ApiError("streaming is not supported by this browser", 0);

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let boundary = buffer.indexOf("\n\n");
    while (boundary >= 0) {
      const chunk = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + 2);
      for (const line of chunk.split("\n")) {
        if (!line.startsWith("data: ")) continue;
        try {
          onEvent(JSON.parse(line.slice(6)) as StreamEvent);
        } catch {
          /* ignore a malformed frame */
        }
      }
      boundary = buffer.indexOf("\n\n");
    }
  }
}

/** Subscribe to a task's progress with EventSource (GET, read-only). */
export function watchTask(
  taskId: string,
  onEvent: (event: StreamEvent) => void,
  onClose: () => void,
): () => void {
  const source = new EventSource(`/api/tasks/${taskId}/events?since=0`);
  source.onmessage = (message) => {
    try {
      const event = JSON.parse(message.data) as StreamEvent;
      onEvent(event);
      if (event.kind === "done") {
        source.close();
        onClose();
      }
    } catch {
      /* ignore */
    }
  };
  source.onerror = () => {
    source.close();
    onClose();
  };
  return () => source.close();
}
