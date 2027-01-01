import { useState } from "react";
import { useParams } from "react-router-dom";

import { ApiError, errorMessage } from "../api/client";
import { useAgentsQuery, useThreadQuery } from "../api/queries";
import type { AgentInfo, ThreadDetail } from "../api/types";
import {
  ChatView,
  ThreadLoadError,
  ThreadLoading,
} from "../components/ChatView";
import { ChangesView } from "../components/ChangesView";
import { ThreadNotFoundPage } from "./HomePage";
import styles from "./ThreadPage.module.css";

type ThreadTab = "chat" | "changes";

function ThreadWorkspace({
  thread,
  agents,
}: {
  thread: ThreadDetail;
  agents: AgentInfo[];
}) {
  const [activeTab, setActiveTab] = useState<ThreadTab>("chat");

  return (
    <>
      <div className={styles.tabs} role="tablist" aria-label="Thread views">
        <button
          type="button"
          role="tab"
          id="thread-tab-chat"
          className={
            activeTab === "chat"
              ? `${styles.tab} ${styles.tabActive}`
              : styles.tab
          }
          aria-selected={activeTab === "chat"}
          aria-controls="thread-panel-chat"
          onClick={() => setActiveTab("chat")}
        >
          Chat
        </button>
        <button
          type="button"
          role="tab"
          id="thread-tab-changes"
          className={
            activeTab === "changes"
              ? `${styles.tab} ${styles.tabActive}`
              : styles.tab
          }
          aria-selected={activeTab === "changes"}
          aria-controls="thread-panel-changes"
          onClick={() => setActiveTab("changes")}
        >
          Changes
        </button>
      </div>

      <div
        role="tabpanel"
        id="thread-panel-chat"
        aria-labelledby="thread-tab-chat"
        hidden={activeTab !== "chat"}
      >
        <ChatView thread={thread} agents={agents} />
      </div>
      <div
        role="tabpanel"
        id="thread-panel-changes"
        aria-labelledby="thread-tab-changes"
        hidden={activeTab !== "changes"}
      >
        {activeTab === "changes" ? <ChangesView thread={thread} /> : null}
      </div>
    </>
  );
}

export function ThreadPage() {
  const { threadId } = useParams<{ threadId: string }>();
  const threadQuery = useThreadQuery(threadId ?? null);
  const agentsQuery = useAgentsQuery();

  if (!threadId) {
    return <ThreadNotFoundPage />;
  }

  if (threadQuery.isPending) {
    return <ThreadLoading />;
  }

  if (threadQuery.isError) {
    if (
      threadQuery.error instanceof ApiError &&
      threadQuery.error.status === 404
    ) {
      return <ThreadNotFoundPage />;
    }
    return (
      <ThreadLoadError
        message={errorMessage(threadQuery.error)}
        onRetry={() => {
          void threadQuery.refetch();
        }}
      />
    );
  }

  return (
    <ThreadWorkspace
      key={threadQuery.data.id}
      thread={threadQuery.data}
      agents={agentsQuery.data ?? []}
    />
  );
}
