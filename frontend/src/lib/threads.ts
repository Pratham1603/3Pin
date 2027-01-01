import type { Thread, ThreadDetail } from "../api/types";

export function projectFolder(
  thread: Pick<Thread, "workspace" | "source_workspace">,
): string {
  return thread.source_workspace || thread.workspace || ".";
}

export function projectLabel(path: string): string {
  const cleaned = path.replace(/[\\/]+$/, "");
  const parts = cleaned.split(/[\\/]+/).filter(Boolean);
  return parts[parts.length - 1] ?? path;
}

export interface ThreadGroup {
  key: string;
  label: string;
  path: string;
  threads: Thread[];
}

export function groupThreadsByProject(threads: Thread[]): ThreadGroup[] {
  const groups = new Map<string, ThreadGroup>();
  for (const thread of threads) {
    const path = projectFolder(thread);
    const existing = groups.get(path);
    if (existing) {
      existing.threads.push(thread);
    } else {
      groups.set(path, {
        key: path,
        label: projectLabel(path),
        path,
        threads: [thread],
      });
    }
  }
  return [...groups.values()];
}

export function filterThreads(threads: Thread[], search: string): Thread[] {
  const needle = search.trim().toLocaleLowerCase();
  if (!needle) {
    return threads;
  }
  return threads.filter((thread) =>
    thread.title.toLocaleLowerCase().includes(needle),
  );
}

export function mergeThreadIntoDetail(
  current: ThreadDetail | undefined,
  updated: Thread,
): ThreadDetail | undefined {
  return current
    ? { ...current, ...updated, messages: current.messages }
    : current;
}
