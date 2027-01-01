import { useState, type FormEvent, type KeyboardEvent } from "react";

import common from "../styles/common.module.css";
import styles from "./Composer.module.css";

interface ComposerProps {
  isRunning: boolean;
  stopping: boolean;
  onSend: (content: string) => Promise<boolean>;
  onStop: () => void;
}

export function Composer({
  isRunning,
  stopping,
  onSend,
  onStop,
}: ComposerProps) {
  const [draft, setDraft] = useState("");
  const [submitting, setSubmitting] = useState(false);

  async function submit() {
    const content = draft.trim();
    if (!content || isRunning || submitting) {
      return;
    }
    setSubmitting(true);
    let sent = false;
    try {
      sent = await onSend(content);
    } catch {
      // Keep the draft when the send request fails.
    } finally {
      setSubmitting(false);
    }
    if (sent) {
      setDraft("");
    }
  }

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void submit();
  }

  function handleKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (
      event.key === "Enter" &&
      !event.shiftKey &&
      !event.nativeEvent.isComposing
    ) {
      event.preventDefault();
      void submit();
    }
  }

  const disabled = isRunning || submitting;

  return (
    <div className={styles.composer}>
      <form className={styles.form} onSubmit={handleSubmit}>
        <textarea
          className={styles.input}
          aria-label="Message the agent"
          placeholder={
            isRunning ? "Agent is running..." : "Message the agent..."
          }
          value={draft}
          rows={2}
          disabled={disabled}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={handleKeyDown}
        />
        <div className={styles.actions}>
          {isRunning ? (
            <button
              type="button"
              className={`${common.button} ${common.ghost}`}
              disabled={stopping}
              onClick={onStop}
            >
              {stopping ? "Stopping…" : "Stop"}
            </button>
          ) : (
            <button
              type="submit"
              className={`${common.button} ${common.primary}`}
              disabled={disabled || draft.trim().length === 0}
            >
              {submitting ? "Sending…" : "Send"}
            </button>
          )}
        </div>
      </form>
      {isRunning ? (
        <p className={styles.hint}>Stuck? Stop and retry.</p>
      ) : null}
    </div>
  );
}
