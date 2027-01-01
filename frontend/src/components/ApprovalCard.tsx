import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useId, useState } from "react";

import {
  ApiError,
  errorMessage,
  submitApproval,
} from "../api/client";
import { queryKeys } from "../api/queries";
import type {
  ApprovalDecision,
  PendingApproval,
  ThreadDetail,
} from "../api/types";
import { summarizeApproval } from "../lib/approvals";
import { mergeThreadIntoDetail } from "../lib/threads";
import common from "../styles/common.module.css";
import styles from "./ApprovalCard.module.css";
import { useToast } from "./toast-context";

interface ApprovalCardProps {
  threadId: string;
  approval: PendingApproval;
}

export function ApprovalCard({ threadId, approval }: ApprovalCardProps) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const headingId = useId();
  const [decided, setDecided] = useState<{
    requestId: string;
    decision: ApprovalDecision;
  } | null>(null);
  const currentDecision =
    decided?.requestId === approval.request_id ? decided.decision : null;
  const summary = summarizeApproval(approval);

  const mutation = useMutation({
    mutationFn: (decision: ApprovalDecision) =>
      submitApproval(threadId, approval.request_id, decision),
    onSuccess: (updated, decision) => {
      queryClient.setQueryData<ThreadDetail>(
        queryKeys.thread(threadId),
        (current) => mergeThreadIntoDetail(current, updated),
      );
      void queryClient.invalidateQueries({
        queryKey: queryKeys.thread(threadId),
      });
      void queryClient.invalidateQueries({ queryKey: queryKeys.threadList });
      toast.info(decision === "approve" ? "Approved once." : "Declined.");
    },
    onError: (error) => {
      toast.error(errorMessage(error));
      if (
        error instanceof ApiError &&
        (error.status === 404 || error.status === 409)
      ) {
        void queryClient.invalidateQueries({
          queryKey: queryKeys.thread(threadId),
        });
        void queryClient.invalidateQueries({ queryKey: queryKeys.threadList });
      }
    },
  });

  const busy = currentDecision !== null || mutation.isPending;

  function decide(decision: ApprovalDecision) {
    if (busy) {
      return;
    }
    setDecided({ requestId: approval.request_id, decision });
    mutation.mutate(decision);
  }

  const showEditPreview = summary.isEdit || summary.editPreview !== null;
  const riskTone =
    summary.riskLabel === "Runs a command"
      ? "command"
      : summary.riskLabel === "Writes files"
        ? "writes"
        : summary.riskLabel === "Reads"
          ? "reads"
          : "other";

  return (
    <section
      className={styles.card}
      aria-labelledby={headingId}
      data-request-id={approval.request_id}
    >
      <div className={styles.header}>
        <div>
          <h2 id={headingId} className={styles.heading}>
            Approval required
          </h2>
          <p className={styles.kind}>
            Tool kind: <code>{summary.toolKind}</code>
          </p>
        </div>
        <span className={styles.risk} data-risk={riskTone}>
          {summary.riskLabel}
        </span>
      </div>

      {summary.command ? (
        <>
          {summary.title !== summary.command ? (
            <p className={styles.toolTitle}>
              <span className={styles.fieldLabel}>Tool:</span>{" "}
              {summary.title}
            </p>
          ) : null}
          <pre className={styles.command} aria-label="Command">
            {summary.command}
          </pre>
        </>
      ) : (
        <>
          <p className={styles.toolTitle}>
            <span className={styles.fieldLabel}>Action:</span>{" "}
            {summary.title}
          </p>
          {summary.description ? (
            <pre className={styles.command} aria-label="Action details">
              {summary.description}
            </pre>
          ) : null}
        </>
      )}

      {summary.filePaths.length > 0 ? (
        <div className={styles.files}>
          <span className={styles.fieldLabel}>Files:</span>
          <ul className={styles.fileList}>
            {summary.filePaths.map((path) => (
              <li key={path}>
                <code>{path}</code>
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      {showEditPreview ? (
        <div className={styles.section}>
          <h3 className={styles.subheading}>Edit preview</h3>
          {summary.editPreview ? (
            <pre className={styles.preview} aria-label="Edit preview">
              {summary.editPreview}
            </pre>
          ) : (
            <p className={styles.muted}>
              This edit request did not include content to preview.
            </p>
          )}
        </div>
      ) : null}

      <details className={styles.raw}>
        <summary>Raw details</summary>
        <pre className={styles.rawPre}>{summary.rawDetailsJson}</pre>
      </details>

      <div className={styles.actions}>
        <button
          type="button"
          className={`${common.button} ${common.primary}`}
          disabled={busy}
          onClick={() => decide("approve")}
        >
          Approve
        </button>
        <button
          type="button"
          className={`${common.button} ${common.ghost}`}
          disabled={busy}
          onClick={() => decide("decline")}
        >
          Decline
        </button>
        {mutation.isPending ? (
          <span className={styles.status} role="status">
            Submitting decision...
          </span>
        ) : mutation.isError ? (
          <span className={styles.status} role="status">
            Decision failed. Check the request state.
          </span>
        ) : currentDecision ? (
          <span className={styles.status} role="status">
            Decision sent.
          </span>
        ) : null}
      </div>
      <p className={styles.note}>
        One-time decision for this request. No persistent permission is
        granted.
      </p>
    </section>
  );
}
