import { afterEach, describe, expect, it, vi } from "vitest";

import { openThreadEventStream, threadEventsUrl } from "./events";
import type { AgentEvent } from "./types";

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  readonly url: string;
  readonly options: EventSourceInit | undefined;
  readonly listeners = new Map<string, Array<(event: Event) => void>>();

  constructor(url: string, options?: EventSourceInit) {
    this.url = url;
    this.options = options;
    FakeEventSource.instances.push(this);
  }

  addEventListener(type: string, listener: (event: Event) => void) {
    const existing = this.listeners.get(type) ?? [];
    existing.push(listener);
    this.listeners.set(type, existing);
  }

  emit(type: string, event: Event) {
    for (const listener of this.listeners.get(type) ?? []) {
      listener(event);
    }
  }

  close() {
    return undefined;
  }
}

afterEach(() => {
  FakeEventSource.instances = [];
  vi.unstubAllGlobals();
});

describe("thread event stream", () => {
  it("builds cursor URLs with encoded thread ids", () => {
    expect(threadEventsUrl("thread/one", "e1:4")).toBe(
      "/api/threads/thread%2Fone/events/stream?after=e1%3A4",
    );
    expect(threadEventsUrl("t1", null)).toBe(
      "/api/threads/t1/events/stream",
    );
  });

  it("opens EventSource with credentials and parses agent events", () => {
    vi.stubGlobal("EventSource", FakeEventSource);
    const onEvent = vi.fn<(event: AgentEvent) => void>();
    const onError = vi.fn<(event: Event) => void>();
    const source = openThreadEventStream({
      threadId: "t1",
      after: "e1:2",
      onEvent,
      onError,
    });

    const fake = FakeEventSource.instances[0];
    expect(fake).toBeDefined();
    expect(source).toBe(fake);
    expect(fake?.url).toBe("/api/threads/t1/events/stream?after=e1%3A2");
    expect(fake?.options).toEqual({ withCredentials: true });

    const payload: AgentEvent = {
      id: "e1:3",
      thread_id: "t1",
      run_id: "r1",
      type: "text",
      text: "hello",
      is_error: false,
      metadata: {},
      timestamp: "2026-12-08T10:00:00Z",
    };
    fake?.emit(
      "agent",
      new MessageEvent("agent", { data: JSON.stringify(payload) }),
    );
    expect(onEvent).toHaveBeenCalledWith(payload);

    fake?.emit("agent", new MessageEvent("agent", { data: "not-json" }));
    expect(onError).toHaveBeenCalledTimes(1);
  });
});
