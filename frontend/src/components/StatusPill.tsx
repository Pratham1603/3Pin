import type { ThreadStatus } from "../api/types";
import styles from "./StatusPill.module.css";

interface StatusPillProps {
  status: ThreadStatus;
  awaitingApproval?: boolean;
}

function pillClass(status: ThreadStatus, awaitingApproval: boolean): string {
  if (status === "running" && awaitingApproval) {
    return styles.awaiting ?? "";
  }
  switch (status) {
    case "idle":
      return styles.idle ?? "";
    case "running":
      return styles.running ?? "";
    case "stopped":
      return styles.stopped ?? "";
    case "error":
      return styles.error ?? "";
  }
}

export function StatusPill({
  status,
  awaitingApproval = false,
}: StatusPillProps) {
  const awaiting = status === "running" && awaitingApproval;
  const label = awaiting
    ? "Awaiting approval"
    : `${status.charAt(0).toUpperCase()}${status.slice(1)}`;
  return (
    <span
      className={`${styles.pill} ${pillClass(status, awaitingApproval)}`}
      data-status={awaiting ? "awaiting_approval" : status}
    >
      <span className={styles.dot} aria-hidden="true" />
      {label}
    </span>
  );
}
