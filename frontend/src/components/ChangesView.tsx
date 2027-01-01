import { useMemo, useState } from "react";

import { errorMessage } from "../api/client";
import { useThreadDiffQuery } from "../api/queries";
import type { ThreadDetail } from "../api/types";
import {
  buildSideBySideRows,
  parseUnifiedDiff,
  type DiffFile,
  type DiffLine,
} from "../lib/diff";
import common from "../styles/common.module.css";
import styles from "./ChangesView.module.css";

type DiffViewMode = "unified" | "side-by-side";

function shortCommit(commit: string): string {
  return commit.length > 10 ? commit.slice(0, 10) : commit;
}

function prefixFor(line: DiffLine): string {
  switch (line.kind) {
    case "add":
      return "+";
    case "delete":
      return "-";
    case "context":
      return " ";
    case "meta":
      return "";
  }
}

function DiffFileView({
  file,
  mode,
}: {
  file: DiffFile;
  mode: DiffViewMode;
}) {
  return (
    <section className={styles.file} aria-label={`Diff for ${file.path}`}>
      <header className={styles.fileHeader}>
        <code className={styles.filePath}>{file.path}</code>
        <span className={styles.stats}>
          <span className={styles.additions}>+{file.additions}</span>
          <span className={styles.deletions}>-{file.deletions}</span>
        </span>
      </header>

      {file.hunks.length === 0 ? (
        file.metaLines.length > 0 ? (
          <pre className={styles.rawDiff}>{file.metaLines.join("\n")}</pre>
        ) : (
          <p className={styles.info}>
            {file.isBinary
              ? "Binary file changed."
              : "No textual diff content."}
          </p>
        )
      ) : mode === "unified" ? (
        <div
          className={styles.unified}
          role="group"
          aria-label={`Unified diff for ${file.path}`}
        >
          {file.hunks.map((hunk, hunkIndex) => (
            <div key={`${hunk.header}-${hunkIndex}`} className={styles.hunk}>
              <div className={styles.hunkHeader}>{hunk.header}</div>
              {hunk.lines.map((line, lineIndex) =>
                line.kind === "meta" ? (
                  <div
                    key={`${hunkIndex}-${lineIndex}`}
                    className={styles.metaLine}
                  >
                    {line.text}
                  </div>
                ) : (
                  <div
                    key={`${hunkIndex}-${lineIndex}`}
                    className={styles.line}
                    data-kind={line.kind}
                  >
                    <span className={styles.oldNo}>
                      {line.oldNumber ?? ""}
                    </span>
                    <span className={styles.newNo}>
                      {line.newNumber ?? ""}
                    </span>
                    <span className={styles.prefix}>
                      {prefixFor(line)}
                    </span>
                    <span className={styles.lineText}>{line.text}</span>
                  </div>
                ),
              )}
            </div>
          ))}
        </div>
      ) : (
        <div className={styles.sideWrap}>
          <table
            className={styles.sideTable}
            aria-label={`Side-by-side diff for ${file.path}`}
          >
            <thead>
              <tr>
                <th scope="col">Old</th>
                <th scope="col">New</th>
              </tr>
            </thead>
            {file.hunks.map((hunk, hunkIndex) => (
              <tbody key={`${hunk.header}-${hunkIndex}`}>
                <tr>
                  <td colSpan={2} className={styles.hunkHeader}>
                    {hunk.header}
                  </td>
                </tr>
                {buildSideBySideRows(hunk.lines).map((row, rowIndex) => {
                  if (row.left?.kind === "meta") {
                    return (
                      <tr key={`${hunkIndex}-${rowIndex}`}>
                        <td colSpan={2} className={styles.metaLine}>
                          {row.left.text}
                        </td>
                      </tr>
                    );
                  }
                  return (
                    <tr key={`${hunkIndex}-${rowIndex}`}>
                      <td
                        className={styles.sideCell}
                        data-kind={row.left?.kind ?? "empty"}
                      >
                        {row.left ? (
                          <>
                            <span className={styles.oldNo}>
                              {row.left.oldNumber ?? ""}
                            </span>
                            <span className={styles.prefix}>
                              {row.left.kind === "delete" ? "-" : " "}
                            </span>
                            <span className={styles.lineText}>
                              {row.left.text}
                            </span>
                          </>
                        ) : null}
                      </td>
                      <td
                        className={styles.sideCell}
                        data-kind={row.right?.kind ?? "empty"}
                      >
                        {row.right ? (
                          <>
                            <span className={styles.newNo}>
                              {row.right.newNumber ?? ""}
                            </span>
                            <span className={styles.prefix}>
                              {row.right.kind === "add" ? "+" : " "}
                            </span>
                            <span className={styles.lineText}>
                              {row.right.text}
                            </span>
                          </>
                        ) : null}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            ))}
          </table>
        </div>
      )}
    </section>
  );
}

export function ChangesView({ thread }: { thread: ThreadDetail }) {
  const diffQuery = useThreadDiffQuery(thread.id);
  const [viewMode, setViewMode] = useState<DiffViewMode>("unified");
  const diffText = diffQuery.data?.diff ?? "";
  const files = useMemo(() => parseUnifiedDiff(diffText), [diffText]);
  const untracked = diffQuery.data?.untracked_files ?? [];
  const previews = diffQuery.data?.untracked_previews ?? {};
  const skipped = diffQuery.data?.untracked_skipped ?? {};
  const hasTrackedChanges = diffText.trim().length > 0;

  return (
    <section className={styles.changes} aria-label="Changes">
      <header className={styles.header}>
        <div className={styles.summary}>
          <h2 className={styles.title}>Changes</h2>
          <dl className={styles.meta}>
            <div>
              <dt>Workspace</dt>
              <dd>
                <code>{thread.workspace}</code>
              </dd>
            </div>
            {thread.workspace_mode === "worktree" ? (
              <>
                <div>
                  <dt>Worktree path</dt>
                  <dd>
                    <code>{thread.worktree_path ?? thread.workspace}</code>
                  </dd>
                </div>
                <div>
                  <dt>Branch</dt>
                  <dd>
                    <code>{thread.worktree_branch ?? "managed branch"}</code>
                  </dd>
                </div>
                {thread.worktree_base_commit ? (
                  <div>
                    <dt>Base commit</dt>
                    <dd>
                      <code title={thread.worktree_base_commit}>
                        {shortCommit(thread.worktree_base_commit)}
                      </code>
                    </dd>
                  </div>
                ) : null}
                {thread.source_workspace ? (
                  <div>
                    <dt>Source folder</dt>
                    <dd>
                      <code>{thread.source_workspace}</code>
                    </dd>
                  </div>
                ) : null}
              </>
            ) : null}
          </dl>
        </div>
        <button
          type="button"
          className={`${common.button} ${common.ghost} ${styles.refresh}`}
          disabled={diffQuery.isFetching}
          onClick={() => {
            void diffQuery.refetch();
          }}
        >
          {diffQuery.isFetching ? "Refreshing..." : "Refresh"}
        </button>
      </header>

      {diffQuery.isPending ? (
        <p className={styles.status} role="status">
          Loading changes...
        </p>
      ) : null}

      {diffQuery.isError ? (
        <div className={styles.error} role="alert">
          <p>{errorMessage(diffQuery.error)}</p>
          <button
            type="button"
            className={`${common.button} ${common.ghost}`}
            onClick={() => {
              void diffQuery.refetch();
            }}
          >
            Retry
          </button>
        </div>
      ) : null}

      {diffQuery.data ? (
        !diffQuery.data.is_git_repo ? (
          <p className={`${common.card} ${styles.infoCard}`}>
            This project folder is not a git repository.
          </p>
        ) : (
          <div className={styles.body}>
            {diffQuery.data.truncated ? (
              <p className={styles.warning} role="status">
                Diff output was truncated because it exceeded the display
                limit.
              </p>
            ) : null}

            <div className={styles.trackedHeader}>
              <h3 className={styles.sectionTitle}>Tracked changes</h3>
              {hasTrackedChanges && files.length > 0 ? (
                <div
                  className={styles.viewToggle}
                  role="group"
                  aria-label="Diff view"
                >
                  <button
                    type="button"
                    className={styles.toggleButton}
                    aria-pressed={viewMode === "unified"}
                    onClick={() => setViewMode("unified")}
                  >
                    Unified
                  </button>
                  <button
                    type="button"
                    className={styles.toggleButton}
                    aria-pressed={viewMode === "side-by-side"}
                    onClick={() => setViewMode("side-by-side")}
                  >
                    Side-by-side
                  </button>
                </div>
              ) : null}
            </div>

            {hasTrackedChanges && files.length > 0 ? (
              <div className={styles.files}>
                {files.map((file, index) => (
                  <DiffFileView
                    key={`${file.oldPath}-${file.newPath}-${index}`}
                    file={file}
                    mode={viewMode}
                  />
                ))}
              </div>
            ) : hasTrackedChanges ? (
              <pre className={styles.rawDiff}>{diffText}</pre>
            ) : (
              <p className={styles.info}>
                No tracked changes in the working tree.
              </p>
            )}

            <section
              className={styles.untracked}
              aria-labelledby="untracked-files-heading"
            >
              <h3
                id="untracked-files-heading"
                className={styles.sectionTitle}
              >
                Untracked files
              </h3>
              {untracked.length === 0 ? (
                <p className={styles.info}>No untracked files.</p>
              ) : (
                <ul className={styles.untrackedList}>
                  {untracked.map((path, index) => {
                    const preview = previews[path];
                    const hasPreview = typeof preview === "string";
                    const skippedReason = skipped[path];
                    return (
                      <li
                        key={`${path}-${index}`}
                        className={styles.untrackedItem}
                      >
                        {hasPreview ? (
                          <details>
                            <summary>
                              <code>{path}</code>
                            </summary>
                            <pre className={styles.preview}>{preview}</pre>
                          </details>
                        ) : (
                          <>
                            <code>{path}</code>
                            {skippedReason ? (
                              <p className={styles.skipped}>
                                {skippedReason}
                              </p>
                            ) : null}
                          </>
                        )}
                      </li>
                    );
                  })}
                </ul>
              )}
            </section>
          </div>
        )
      ) : null}
    </section>
  );
}
