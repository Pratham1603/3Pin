import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import type { ReactElement } from "react";

import { ToastProvider } from "../components/ToastProvider";
import type {
  AgentEvent,
  AgentInfo,
  Message,
  PendingApproval,
  Thread,
  ThreadDetail,
} from "../api/types";
import { vi } from "vitest";

export function createTestQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        retry: false,
        gcTime: 0,
      },
      mutations: {
        retry: false,
      },
    },
  });
}

export function renderWithProviders(ui: ReactElement) {
  const queryClient = createTestQueryClient();
  return {
    queryClient,
    ...render(
      <QueryClientProvider client={queryClient}>
        <ToastProvider>{ui}</ToastProvider>
      </QueryClientProvider>,
    ),
  };
}

export function makeThread(overrides: Partial<Thread> = {}): Thread {
  return {
    id: "t1",
    title: "New thread",
    agent: "fake",
    workspace: "C:\\work\\project",
    source_workspace: "C:\\work\\project",
    workspace_mode: "shared",
    status: "idle",
    awaiting_approval: false,
    settings: { model: null, timeout_seconds: 600, extra_args: [] },
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    ...overrides,
  };
}

export function makeThreadDetail(
  overrides: Partial<ThreadDetail> = {},
): ThreadDetail {
  const base: ThreadDetail = { ...makeThread(), messages: [] };
  return { ...base, ...overrides };
}

export function makeMessage(overrides: Partial<Message> = {}): Message {
  return {
    id: "m1",
    thread_id: "t1",
    role: "user",
    content: "hello",
    created_at: "2026-01-01T00:00:00Z",
    ...overrides,
  };
}

export function makePendingApproval(
  overrides: Partial<PendingApproval> = {},
): PendingApproval {
  return {
    request_id: "req-1",
    tool_call_id: "tc-1",
    tool_kind: "execute",
    title: "Run tests",
    summary: "npm test",
    file_paths: [],
    raw_details: {},
    options: [],
    ...overrides,
  };
}

export function makeAgent(overrides: Partial<AgentInfo> = {}): AgentInfo {
  return {
    name: "fake",
    display_name: "Fake Agent",
    available: true,
    capabilities: {
      supports_approvals: false,
      supports_model_selection: false,
      supports_resume: false,
      supports_stop: true,
      supports_streaming: true,
    },
    ...overrides,
  };
}

export function makeEvent(overrides: Partial<AgentEvent> = {}): AgentEvent {
  return {
    id: "e1:1",
    thread_id: "t1",
    run_id: "r1",
    type: "text",
    text: "hello",
    is_error: false,
    metadata: {},
    timestamp: "2026-01-01T00:00:00Z",
    ...overrides,
  };
}

export class FakeEventSource {
  static instances: FakeEventSource[] = [];
  readonly url: string;
  readonly options: EventSourceInit | undefined;
  readonly listeners = new Map<string, Array<(event: Event) => void>>();
  readonly close = vi.fn();
  readyState = 0;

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

  emitAgent(payload: AgentEvent) {
    this.emit(
      "agent",
      new MessageEvent("agent", { data: JSON.stringify(payload) }),
    );
  }
}
