import type { components } from "./schema";

export type ConfigResponse = components["schemas"]["ConfigResponse"];
export type HealthResponse = components["schemas"]["HealthResponse"];
export type AgentEvent = components["schemas"]["AgentEvent"];
export type SessionResponse = components["schemas"]["SessionResponse"];
export type AgentCapabilities = components["schemas"]["AgentCapabilities"];
export type AgentInfo = components["schemas"]["AgentInfo"];
export type AgentSettings = components["schemas"]["AgentSettings"];
export type ModelOption = components["schemas"]["ModelOption"];
export type Message = components["schemas"]["Message"];
export type RunStartedResponse = components["schemas"]["RunStartedResponse"];
export type TokenUsage = components["schemas"]["TokenUsage"];
export type ThreadStatus = components["schemas"]["ThreadStatus"];
export type PendingApproval = components["schemas"]["PendingApproval"];
export type ApprovalDecision =
  components["schemas"]["ApprovalDecisionRequest"]["decision"];
export type GitDiffResponse = components["schemas"]["GitDiffResponse"];

type SchemaThread = components["schemas"]["Thread"];
type SchemaThreadDetail = components["schemas"]["ThreadDetailResponse"];

export type Thread = SchemaThread & {
  id: string;
  settings: AgentSettings;
};

export type ThreadDetail = SchemaThreadDetail & {
  id: string;
  settings: AgentSettings;
  messages: Message[];
};

export interface CreateThreadInput {
  title?: string;
  agent: string;
  workspace: string;
}

export interface UpdateThreadInput {
  title?: string;
  agent?: string;
  workspace?: string;
  settings?: AgentSettings;
}
