import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";

import {
  errorMessage,
  sendMessage,
  stopThread,
} from "../api/client";
import { queryKeys } from "../api/queries";
import type {
  AgentEvent,
  AgentInfo,
  Message,
  ThreadDetail,
  TokenUsage,
} from "../api/types";
import { useThreadEventStream } from "../hooks/useThreadEventStream";
import { extractTokenUsage, formatTokenUsage } from "../lib/liveEvents";
import { mergeThreadIntoDetail, projectFolder } from "../lib/threads";
import common from "../styles/common.module.css";
import { ApprovalCard } from "./ApprovalCard";
import { Composer } from "./Composer";
import { LiveRunView } from "./LiveRunView";
import { MessageMarkdown } from "./MessageMarkdown";
import { StatusPill } from "./StatusPill";
import { ThreadSettings } from "./ThreadSettings";
import styles from "./ChatView.module.css";
import { useToast } from "./toast-context";

function roleLabel(role: Message["role"]): string {
  switch (role) {
    case "user":
      return "You";
    case "assistant":
      return "Agent";
    case "system":
      return "System";
  }
}

export function ChatView({
  thread,
  agents,
}: {
  thread: ThreadDetail;
  agents: AgentInfo[];
}) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [usage, setUsage] = useState<TokenUsage | null>(null);
  const [baseTitle] = useState(() => document.title);
  const notifiedRequestId = useRef<string | null>(null);

  const isRunning = thread.status === "running";
  const runId = isRunning ? thread.active_run_id ?? null : null;
  const pendingApproval = thread.awaiting_approval
    ? thread.pending_approval ?? null
    : null;

  const handleDone = useCallback(
    (event: AgentEvent) => {
      const doneUsage = extractTokenUsage([event]);
      if (doneUsage) {
        setUsage(doneUsage);
      }
      void queryClient.invalidateQueries({
        queryKey: queryKeys.thread(thread.id),
      });
      void queryClient.invalidateQueries({ queryKey: queryKeys.threadList });
      void queryClient.invalidateQueries({
        queryKey: queryKeys.diff(thread.id),
      });
    },
    [queryClient, thread.id],
  );

  const handleStreamError = useCallback(
    (message: string) => {
      toast.error(message);
    },
    [toast],
  );

  const handleStreamEvent = useCallback(
    (event: AgentEvent) => {
      if (event.type === "permission_request") {
        void queryClient.invalidateQueries({
          queryKey: queryKeys.thread(thread.id),
        });
        void queryClient.invalidateQueries({
          queryKey: queryKeys.threadList,
        });
      }
    },
    [queryClient, thread.id],
  );

  const events = useThreadEventStream({
    threadId: thread.id,
    runId,
    onDone: handleDone,
    onEvent: handleStreamEvent,
    onError: handleStreamError,
  });

  useEffect(() => {
    if (!pendingApproval) {
      notifiedRequestId.current = null;
      return;
    }
    if (notifiedRequestId.current === pendingApproval.request_id) {
      return;
    }
    notifiedRequestId.current = pendingApproval.request_id;
    toast.info(`Approval required: ${pendingApproval.title}`);
  }, [pendingApproval, toast]);

  useEffect(() => {
    document.title = pendingApproval
      ? `(1) Approval required · ${thread.title} · ${baseTitle}`
      : `${thread.title} · ${baseTitle}`;
    return () => {
      document.title = baseTitle;
    };
  }, [baseTitle, pendingApproval, thread.title]);

  const sendMutation = useMutation({
    mutationFn: (content: string) => sendMessage(thread.id, content),
    onSuccess: (started) => {
      setUsage(null);
      queryClient.setQueryData<ThreadDetail>(
        queryKeys.thread(thread.id),
        (current) => {
          if (!current) {
            return current;
          }
          const alreadyPresent = current.messages.some(
            (message) =>
              started.message.id && message.id === started.message.id,
          );
          return {
            ...current,
            status: "running",
            active_run_id: started.run_id,
            awaiting_approval: false,
            pending_approval: null,
            last_error: null,
            messages: alreadyPresent
              ? current.messages
              : [...current.messages, started.message],
          };
        },
      );
      void queryClient.invalidateQueries({ queryKey: queryKeys.threadList });
    },
    onError: (error) => {
      toast.error(errorMessage(error));
    },
  });

  const stopMutation = useMutation({
    mutationFn: () => stopThread(thread.id),
    onSuccess: (updated) => {
      queryClient.setQueryData<ThreadDetail>(
        queryKeys.thread(thread.id),
        (current) => mergeThreadIntoDetail(current, updated),
      );
      void queryClient.invalidateQueries({ queryKey: queryKeys.thread(thread.id) });
      void queryClient.invalidateQueries({ queryKey: queryKeys.threadList });
      toast.info("Stopped the run.");
    },
    onError: (error) => {
      toast.error(errorMessage(error));
    },
  });

  const messages = thread.messages;
  const showEmptyMessage = messages.length === 0 && !isRunning;

  return (
    <section className={styles.thread} aria-labelledby="thread-title">
      <header className={styles.header}>
        <div className={styles.titleGroup}>
          <h1 id="thread-title">{thread.title}</h1>
          <p className={styles.subtitle}>{projectFolder(thread)}</p>
        </div>
        <StatusPill
          status={thread.status}
          awaitingApproval={thread.awaiting_approval}
        />
      </header>

      <ThreadSettings
        thread={thread}
        agents={agents}
        isRunning={isRunning}
        onNewConversation={() => {
          setUsage(null);
        }}
      />

      <div className={styles.chatCard}>
        <div
          className={styles.messages}
          role="log"
          aria-label="Conversation"
          aria-live="off"
        >
          {showEmptyMessage ? (
            <p className={styles.emptyState}>
              Send a message below to start the agent.
            </p>
          ) : null}

          {messages.map((message, index) => (
            <article
              key={message.id ?? `${message.role}-${index}`}
              className={styles.message}
              data-role={message.role}
            >
              <span className={styles.roleLabel}>
                {roleLabel(message.role)}
              </span>
              <MessageMarkdown content={message.content} />
            </article>
          ))}

          {isRunning ? (
            <article className={styles.liveMessage} data-role="assistant">
              <span className={styles.roleLabel}>Agent</span>
              <LiveRunView events={events} />
            </article>
          ) : null}

          {pendingApproval ? (
            <ApprovalCard
              key={pendingApproval.request_id}
              threadId={thread.id}
              approval={pendingApproval}
            />
          ) : null}

          {thread.status === "error" && thread.last_error ? (
            <p className={styles.errorAlert} role="alert">
              Run error: {thread.last_error}
            </p>
          ) : null}

          {usage ? (
            <p className={styles.usageCaption}>{formatTokenUsage(usage)}</p>
          ) : null}
        </div>

        <Composer
          isRunning={isRunning}
          stopping={stopMutation.isPending}
          onSend={async (content) => {
            try {
              await sendMutation.mutateAsync(content);
              return true;
            } catch {
              return false;
            }
          }}
          onStop={() => {
            stopMutation.mutate();
          }}
        />
      </div>
    </section>
  );
}

export function ThreadLoading() {
  return (
    <section className={styles.threadLoading} aria-label="Loading thread">
      <div className={common.card}>
        <p role="status">Loading thread…</p>
      </div>
    </section>
  );
}

export function ThreadLoadError({
  message,
  onRetry,
}: {
  message: string;
  onRetry: () => void;
}) {
  return (
    <section className={styles.threadError} role="alert">
      <div className={common.card}>
        <h1>Cannot load thread</h1>
        <p className={common.muted}>{message}</p>
        <div className={styles.threadErrorActions}>
          <button
            type="button"
            className={`${common.button} ${common.primary}`}
            onClick={onRetry}
          >
            Retry
          </button>
        </div>
      </div>
    </section>
  );
}
