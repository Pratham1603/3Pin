import type {
  AgentInfo,
  ApprovalDecision,
  ConfigResponse,
  CreateThreadInput,
  GitDiffResponse,
  HealthResponse,
  ModelOption,
  RunStartedResponse,
  SessionResponse,
  Thread,
  ThreadDetail,
  UpdateThreadInput,
} from "./types";

export class ApiError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

export function errorMessage(error: unknown): string {
  if (error instanceof Error && error.message) {
    return error.message;
  }
  return "Something went wrong. Please try again.";
}

async function responseErrorMessage(response: Response): Promise<string> {
  try {
    const payload: unknown = await response.json();
    if (
      payload !== null &&
      typeof payload === "object" &&
      "detail" in payload
    ) {
      if (typeof payload.detail === "string") {
        return payload.detail;
      }
      if (Array.isArray(payload.detail)) {
        return payload.detail
          .map((item) => {
            if (item && typeof item === "object" && "msg" in item) {
              return String(item.msg);
            }
            return String(item);
          })
          .join("; ");
      }
    }
  } catch {
    // Fall back to a generic message for non-JSON error bodies.
  }
  return `Request failed with HTTP ${response.status}.`;
}

export async function apiRequest<T>(
  path: string,
  init: RequestInit = {},
): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("Accept", "application/json");
  if (init.body !== undefined) {
    headers.set("Content-Type", "application/json");
  }
  const response = await fetch(path, {
    ...init,
    credentials: "same-origin",
    headers,
  });
  if (!response.ok) {
    throw new ApiError(await responseErrorMessage(response), response.status);
  }
  if (response.status === 204) {
    return undefined as T;
  }
  return (await response.json()) as T;
}

export function isUnauthorized(error: unknown): boolean {
  return error instanceof ApiError && error.status === 401;
}

export function getConfig(): Promise<ConfigResponse> {
  return apiRequest<ConfigResponse>("/api/config");
}

export async function getHealth(): Promise<HealthResponse> {
  const response = await fetch("/health", {
    credentials: "same-origin",
    headers: { Accept: "application/json" },
  });
  if (!response.ok) {
    throw new ApiError(
      await responseErrorMessage(response),
      response.status,
    );
  }
  return (await response.json()) as HealthResponse;
}

export async function exchangeBootstrapCode(code: string): Promise<void> {
  await apiRequest<SessionResponse>("/api/session", {
    method: "POST",
    body: JSON.stringify({ code }),
  });
}

export async function exchangeApiToken(token: string): Promise<void> {
  await apiRequest<SessionResponse>("/api/session", {
    method: "POST",
    headers: { Authorization: `Bearer ${token}` },
  });
}

export function listAgents(): Promise<AgentInfo[]> {
  return apiRequest<AgentInfo[]>("/api/agents");
}

export function listThreads(limit = 100): Promise<Thread[]> {
  return apiRequest<Thread[]>(`/api/threads?limit=${limit}`);
}

export function getThread(threadId: string): Promise<ThreadDetail> {
  return apiRequest<ThreadDetail>(
    `/api/threads/${encodeURIComponent(threadId)}`,
  );
}

export function createThread(input: CreateThreadInput): Promise<Thread> {
  return apiRequest<Thread>("/api/threads", {
    method: "POST",
    body: JSON.stringify(input),
  });
}

function compactUpdateInput(input: UpdateThreadInput): Record<string, unknown> {
  const payload: Record<string, unknown> = {};
  if (input.title !== undefined) {
    payload.title = input.title;
  }
  if (input.agent !== undefined) {
    payload.agent = input.agent;
  }
  if (input.workspace !== undefined) {
    payload.workspace = input.workspace;
  }
  if (input.settings !== undefined) {
    payload.settings = input.settings;
  }
  return payload;
}

export function updateThread(
  threadId: string,
  input: UpdateThreadInput,
): Promise<Thread> {
  return apiRequest<Thread>(`/api/threads/${encodeURIComponent(threadId)}`, {
    method: "PATCH",
    body: JSON.stringify(compactUpdateInput(input)),
  });
}

export function deleteThread(threadId: string): Promise<void> {
  return apiRequest<void>(`/api/threads/${encodeURIComponent(threadId)}`, {
    method: "DELETE",
  });
}

export function getModelOptions(threadId: string): Promise<ModelOption[]> {
  return apiRequest<ModelOption[]>(
    `/api/threads/${encodeURIComponent(threadId)}/model-options`,
  );
}

export function sendMessage(
  threadId: string,
  content: string,
): Promise<RunStartedResponse> {
  return apiRequest<RunStartedResponse>(
    `/api/threads/${encodeURIComponent(threadId)}/messages`,
    {
      method: "POST",
      body: JSON.stringify({ content }),
    },
  );
}

export function stopThread(threadId: string): Promise<Thread> {
  return apiRequest<Thread>(
    `/api/threads/${encodeURIComponent(threadId)}/stop`,
    { method: "POST" },
  );
}

export function startNewConversation(threadId: string): Promise<Thread> {
  return apiRequest<Thread>(
    `/api/threads/${encodeURIComponent(threadId)}/new-conversation`,
    { method: "POST" },
  );
}

export function submitApproval(
  threadId: string,
  requestId: string,
  decision: ApprovalDecision,
): Promise<Thread> {
  return apiRequest<Thread>(
    `/api/threads/${encodeURIComponent(threadId)}/approvals`,
    {
      method: "POST",
      body: JSON.stringify({ request_id: requestId, decision }),
    },
  );
}

export function getThreadDiff(threadId: string): Promise<GitDiffResponse> {
  return apiRequest<GitDiffResponse>(
    `/api/threads/${encodeURIComponent(threadId)}/diff`,
  );
}
