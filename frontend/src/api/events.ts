import type { AgentEvent } from "./types";

export interface ThreadStreamOptions {
  threadId: string;
  after?: string | null;
  onEvent: (event: AgentEvent) => void;
  onOpen?: () => void;
  onError?: (event: Event) => void;
}

export function threadEventsUrl(
  threadId: string,
  after?: string | null,
): string {
  const base = `/api/threads/${encodeURIComponent(threadId)}/events/stream`;
  if (!after) {
    return base;
  }
  const params = new URLSearchParams({ after });
  return `${base}?${params.toString()}`;
}

export function openThreadEventStream({
  threadId,
  after,
  onEvent,
  onOpen,
  onError,
}: ThreadStreamOptions): EventSource {
  const source = new EventSource(threadEventsUrl(threadId, after), {
    withCredentials: true,
  });
  source.addEventListener("agent", (event) => {
    const message = event as MessageEvent<string>;
    try {
      const parsed = JSON.parse(message.data) as AgentEvent;
      onEvent(parsed);
    } catch {
      onError?.(event);
    }
  });
  source.addEventListener("open", () => {
    onOpen?.();
  });
  source.addEventListener("error", (event) => {
    onError?.(event);
  });
  return source;
}
