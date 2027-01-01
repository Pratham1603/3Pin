import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useId, useState, type FormEvent } from "react";

import {
  errorMessage,
  startNewConversation,
  updateThread,
} from "../api/client";
import {
  queryKeys,
  useModelOptionsQuery,
} from "../api/queries";
import type {
  AgentInfo,
  ThreadDetail,
  UpdateThreadInput,
} from "../api/types";
import { mergeThreadIntoDetail } from "../lib/threads";
import common from "../styles/common.module.css";
import styles from "./ThreadSettings.module.css";
import { useToast } from "./toast-context";

interface ThreadSettingsProps {
  thread: ThreadDetail;
  agents: AgentInfo[];
  isRunning: boolean;
  onNewConversation?: () => void;
}

export function ThreadSettings({
  thread,
  agents,
  isRunning,
  onNewConversation,
}: ThreadSettingsProps) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const folderInputId = useId();
  const currentWorkspace = thread.source_workspace || thread.workspace;
  const [workspaceEdit, setWorkspaceEdit] = useState({
    base: currentWorkspace,
    value: currentWorkspace,
  });
  const workspaceDraft =
    workspaceEdit.base === currentWorkspace
      ? workspaceEdit.value
      : currentWorkspace;
  function setWorkspaceDraft(value: string) {
    setWorkspaceEdit({ base: currentWorkspace, value });
  }

  const agentInfo = agents.find((agent) => agent.name === thread.agent);
  const supportsModelSelection =
    agentInfo?.capabilities.supports_model_selection ?? false;
  const canLoadModels = supportsModelSelection && !isRunning;
  const modelOptionsQuery = useModelOptionsQuery(thread.id, canLoadModels);
  const modelOptions = modelOptionsQuery.data ?? [];

  const updateMutation = useMutation({
    mutationFn: (input: UpdateThreadInput) =>
      updateThread(thread.id, input),
    onSuccess: (updated) => {
      queryClient.setQueryData<ThreadDetail>(
        queryKeys.thread(thread.id),
        (current) => mergeThreadIntoDetail(current, updated),
      );
      void queryClient.invalidateQueries({ queryKey: queryKeys.threads });
    },
    onError: (error) => {
      toast.error(errorMessage(error));
    },
  });

  const newConversationMutation = useMutation({
    mutationFn: () => startNewConversation(thread.id),
    onSuccess: (updated) => {
      queryClient.setQueryData<ThreadDetail>(
        queryKeys.thread(thread.id),
        (current) => mergeThreadIntoDetail(current, updated),
      );
      void queryClient.invalidateQueries({ queryKey: queryKeys.threads });
      onNewConversation?.();
      toast.info("Started a new conversation.");
    },
    onError: (error) => {
      toast.error(errorMessage(error));
    },
  });

  const agentNames = agents.map((agent) => agent.name);
  if (!agentNames.includes(thread.agent)) {
    agentNames.push(thread.agent);
  }
  const agentLabels = new Map(
    agents.map((agent) => [agent.name, agent.display_name]),
  );

  const modelValues = modelOptions.map((option) => option.value);
  const modelNames = new Map(
    modelOptions.map((option) => [option.value, option.name]),
  );
  const savedModel = thread.settings.model ?? "";
  const modelValue = modelValues.includes(savedModel) ? savedModel : "";

  function submitWorkspace(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const workspace = workspaceDraft.trim();
    if (!workspace || workspace === currentWorkspace) {
      setWorkspaceDraft(currentWorkspace);
      return;
    }
    updateMutation.mutate({ workspace });
  }

  const saving = updateMutation.isPending;
  const startingNew = newConversationMutation.isPending;
  const controlsDisabled = isRunning || saving;

  return (
    <div className={styles.settings} aria-label="Thread settings">
      <div className={styles.field}>
        <label className={styles.label} htmlFor={`${folderInputId}-agent`}>
          Agent
        </label>
        <select
          id={`${folderInputId}-agent`}
          className={styles.control}
          value={thread.agent}
          disabled={controlsDisabled}
          onChange={(event) => {
            const agent = event.target.value;
            if (agent === thread.agent) {
              return;
            }
            updateMutation.mutate({
              agent,
              settings: { ...thread.settings, model: null },
            });
          }}
        >
          {agentNames.map((name) => (
            <option key={name} value={name}>
              {agentLabels.get(name) ?? name}
            </option>
          ))}
        </select>
      </div>

      <div className={styles.field}>
        <label className={styles.label} htmlFor={`${folderInputId}-folder`}>
          Project folder
        </label>
        <form className={styles.workspaceRow} onSubmit={submitWorkspace}>
          <input
            id={`${folderInputId}-folder`}
            className={styles.control}
            value={workspaceDraft}
            title="Local folder path inside the allowed workspace roots"
            disabled={
              isRunning || thread.workspace_mode === "worktree" || saving
            }
            onChange={(event) => setWorkspaceDraft(event.target.value)}
          />
          <button
            type="submit"
            className={styles.smallButton}
            disabled={
              isRunning ||
              thread.workspace_mode === "worktree" ||
              saving ||
              workspaceDraft.trim() === currentWorkspace
            }
          >
            {saving ? "Saving…" : "Save folder"}
          </button>
        </form>
        {thread.workspace_mode === "worktree" ? (
          <p className={styles.caption}>
            Isolated worktree: {thread.workspace} ·{" "}
            {thread.worktree_branch ?? "managed branch"}
          </p>
        ) : thread.workspace_notice ? (
          <p className={styles.caption}>{thread.workspace_notice}</p>
        ) : null}
      </div>

      {supportsModelSelection ? (
        <div className={styles.field}>
          <label className={styles.label} htmlFor={`${folderInputId}-model`}>
            Model
          </label>
          {modelOptions.length > 0 ? (
            <select
              id={`${folderInputId}-model`}
              className={styles.control}
              value={modelValue}
              disabled={controlsDisabled}
              onChange={(event) => {
                const model = event.target.value || null;
                updateMutation.mutate({
                  settings: { ...thread.settings, model },
                });
              }}
            >
              <option value="">Agent default</option>
              {modelOptions.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.name}
                </option>
              ))}
            </select>
          ) : isRunning ? (
            <p className={styles.caption}>
              Model choices are unavailable while the thread is running.
            </p>
          ) : modelOptionsQuery.isPending ? (
            <p className={styles.caption}>Loading model choices…</p>
          ) : (
            <p className={styles.caption}>
              Model choices are unavailable for this workspace right now.
            </p>
          )}
          {modelOptions.length > 0 && savedModel && modelValue === "" ? (
            <p className={styles.caption}>
              Previously selected model {modelNames.get(savedModel) ?? savedModel}{" "}
              is not offered by this agent.
            </p>
          ) : null}
        </div>
      ) : null}

      <div className={`${styles.field} ${styles.actionField}`}>
        <button
          type="button"
          className={`${common.button} ${common.ghost} ${styles.newConversation}`}
          disabled={isRunning || startingNew}
          title="Clear this thread's agent context. Existing messages stay visible."
          onClick={() => newConversationMutation.mutate()}
        >
          {startingNew ? "Starting…" : "New conversation"}
        </button>
      </div>
    </div>
  );
}

