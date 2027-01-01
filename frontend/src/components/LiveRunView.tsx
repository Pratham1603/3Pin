import { useMemo } from "react";

import { buildLiveBlocks } from "../lib/liveEvents";
import type { AgentEvent } from "../api/types";
import { MessageMarkdown } from "./MessageMarkdown";
import styles from "./LiveRunView.module.css";

const TOOL_STATE_LABELS = {
  running: "Running",
  ok: "OK",
  error: "Error",
  declined: "Declined",
} as const;

export function LiveRunView({ events }: { events: AgentEvent[] }) {
  const blocks = useMemo(() => buildLiveBlocks(events), [events]);

  if (blocks.length === 0) {
    return (
      <div className={styles.live} aria-label="Live agent output">
        <p className={styles.waiting} role="status">
          Waiting for agent output…
        </p>
      </div>
    );
  }

  return (
    <div
      className={styles.live}
      aria-label="Live agent output"
      aria-live="polite"
    >
      {blocks.map((block) => {
        switch (block.kind) {
          case "text":
            return (
              <MessageMarkdown key={block.key} content={block.text} />
            );
          case "thought":
            return (
              <details key={block.key} className={styles.thought}>
                <summary>Thinking…</summary>
                <div className={styles.thoughtBody}>
                  <MessageMarkdown content={block.text} />
                </div>
              </details>
            );
          case "caption":
            return (
              <p
                key={block.key}
                className={styles.caption}
                data-kind={block.captionKind}
              >
                {block.text}
              </p>
            );
          case "tool": {
            const output =
              block.output ??
              (block.state === "declined" ? "Declined by you" : null);
            const showTitle =
              block.title && block.title !== block.toolName
                ? block.title
                : null;
            return (
              <div
                key={block.key}
                className={styles.toolStep}
                data-state={block.state}
              >
                <div className={styles.toolHeader}>
                  <span className={styles.toolBadge}>
                    {TOOL_STATE_LABELS[block.state]}
                  </span>
                  <span className={styles.toolName}>{block.toolName}</span>
                  {showTitle ? (
                    <span className={styles.toolTitle}>{showTitle}</span>
                  ) : null}
                </div>
                {output ? (
                  <pre className={styles.toolOutput}>{output}</pre>
                ) : null}
              </div>
            );
          }
          case "error":
            return (
              <p key={block.key} className={styles.errorBlock} role="alert">
                {block.text}
              </p>
            );
        }
      })}
    </div>
  );
}
