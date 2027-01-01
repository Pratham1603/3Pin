import { useQuery } from "@tanstack/react-query";

import {
  getConfig,
  getHealth,
  getModelOptions,
  getThread,
  getThreadDiff,
  listAgents,
  listThreads,
} from "./client";

export const queryKeys = {
  config: ["config"] as const,
  health: ["health"] as const,
  agents: ["agents"] as const,
  threads: ["threads"] as const,
  threadList: ["threads", "list"] as const,
  thread: (threadId: string) => ["threads", "detail", threadId] as const,
  modelOptions: (threadId: string) =>
    ["threads", "model-options", threadId] as const,
  diff: (threadId: string) => ["threads", "diff", threadId] as const,
};

export function useConfigQuery() {
  return useQuery({
    queryKey: queryKeys.config,
    queryFn: getConfig,
    retry: false,
  });
}

export function useHealthQuery() {
  return useQuery({
    queryKey: queryKeys.health,
    queryFn: getHealth,
    retry: false,
    refetchInterval: 10_000,
  });
}

export function useAgentsQuery() {
  return useQuery({
    queryKey: queryKeys.agents,
    queryFn: listAgents,
    retry: false,
    staleTime: 30_000,
  });
}

export function useThreadsQuery() {
  return useQuery({
    queryKey: queryKeys.threadList,
    queryFn: () => listThreads(100),
    retry: false,
  });
}

export function useThreadQuery(threadId: string | null) {
  return useQuery({
    queryKey: queryKeys.thread(threadId ?? ""),
    queryFn: () => getThread(threadId ?? ""),
    enabled: Boolean(threadId),
    retry: false,
  });
}

export function useModelOptionsQuery(
  threadId: string,
  enabled: boolean,
) {
  return useQuery({
    queryKey: queryKeys.modelOptions(threadId),
    queryFn: () => getModelOptions(threadId),
    enabled: enabled && Boolean(threadId),
    retry: false,
  });
}

export function useThreadDiffQuery(threadId: string, enabled = true) {
  return useQuery({
    queryKey: queryKeys.diff(threadId),
    queryFn: () => getThreadDiff(threadId),
    enabled: enabled && Boolean(threadId),
    retry: false,
  });
}
