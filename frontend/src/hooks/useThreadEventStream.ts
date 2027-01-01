import { useEffect, useRef, useState } from "react";

import { openThreadEventStream } from "../api/events";
import type { AgentEvent } from "../api/types";

interface ThreadEventStreamOptions {
  threadId: string | null;
  runId: string | null;
  onDone: (event: AgentEvent) => void;
  onEvent?: (event: AgentEvent) => void;
  onError?: (message: string) => void;
}

interface StreamState {
  threadId: string;
  runId: string;
  events: AgentEvent[];
}

const NO_EVENTS: AgentEvent[] = [];

export function useThreadEventStream({
  threadId,
  runId,
  onDone,
  onEvent,
  onError,
}: ThreadEventStreamOptions): AgentEvent[] {
  const [streamState, setStreamState] = useState<StreamState | null>(null);
  const onDoneRef = useRef(onDone);
  const onEventRef = useRef(onEvent);
  const onErrorRef = useRef(onError);

  useEffect(() => {
    onDoneRef.current = onDone;
  }, [onDone]);

  useEffect(() => {
    onEventRef.current = onEvent;
  }, [onEvent]);

  useEffect(() => {
    onErrorRef.current = onError;
  }, [onError]);

  useEffect(() => {
    if (!threadId || !runId) {
      return;
    }

    const seen = new Set<string>();
    let eventIndex = 0;
    let done = false;
    let errorShown = false;

    const source = openThreadEventStream({
      threadId,
      onEvent: (event) => {
        if (event.run_id !== runId) {
          return;
        }
        const key = event.id ?? `live-${eventIndex}`;
        eventIndex += 1;
        if (seen.has(key)) {
          return;
        }
        seen.add(key);
        setStreamState((current) => {
          if (
            current === null ||
            current.threadId !== threadId ||
            current.runId !== runId
          ) {
            return { threadId, runId, events: [event] };
          }
          return {
            ...current,
            events: [...current.events, event],
          };
        });
        onEventRef.current?.(event);
        if (event.type === "done" && !done) {
          done = true;
          source.close();
          onDoneRef.current(event);
        }
      },
      onError: () => {
        if (!errorShown && !done) {
          errorShown = true;
          onErrorRef.current?.("Live updates disconnected. Reconnecting…");
        }
      },
    });

    return () => {
      source.close();
    };
  }, [threadId, runId]);

  if (
    streamState !== null &&
    streamState.threadId === threadId &&
    streamState.runId === runId
  ) {
    return streamState.events;
  }
  return NO_EVENTS;
}
