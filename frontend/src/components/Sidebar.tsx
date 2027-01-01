import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";

import {
  deleteThread,
  errorMessage,
  updateThread,
} from "../api/client";
import { queryKeys, useThreadsQuery } from "../api/queries";
import type { Thread } from "../api/types";
import {
  filterThreads,
  groupThreadsByProject,
} from "../lib/threads";
import { ConfirmDialog } from "./ConfirmDialog";
import { NewThreadButton } from "./NewThreadButton";
import styles from "./Sidebar.module.css";
import { useToast } from "./toast-context";

const NAV_ITEMS = [
  { key: "threads", to: "/", label: "Threads" },
  { key: "runs", to: "/runs", label: "Runs" },
  { key: "setup", to: "/setup", label: "Setup" },
] as const;

function activeThreadIdFromPath(pathname: string): string | null {
  if (!pathname.startsWith("/threads/")) {
    return null;
  }
  const raw = pathname.slice("/threads/".length).split("/")[0];
  return raw ? decodeURIComponent(raw) : null;
}

export function Sidebar() {
  const location = useLocation();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const toast = useToast();
  const threadsQuery = useThreadsQuery();
  const [search, setSearch] = useState("");
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState("");
  const [deletingThread, setDeletingThread] = useState<Thread | null>(null);

  const activeThreadId = activeThreadIdFromPath(location.pathname);
  const threads = threadsQuery.data ?? [];

  const renameMutation = useMutation({
    mutationFn: ({
      threadId,
      title,
    }: {
      threadId: string;
      title: string;
    }) => updateThread(threadId, { title }),
    onSuccess: () => {
      setRenamingId(null);
      void queryClient.invalidateQueries({ queryKey: queryKeys.threads });
    },
    onError: (error) => {
      toast.error(errorMessage(error));
    },
  });

  const deleteMutation = useMutation({
    mutationFn: (threadId: string) => deleteThread(threadId),
    onSuccess: (_result, threadId) => {
      setDeletingThread(null);
      queryClient.removeQueries({ queryKey: queryKeys.thread(threadId) });
      void queryClient.invalidateQueries({ queryKey: queryKeys.threadList });
      if (threadId === activeThreadId) {
        navigate("/");
      }
      toast.info("Thread deleted.");
    },
    onError: (error) => {
      toast.error(errorMessage(error));
    },
  });

  const navActive = (key: (typeof NAV_ITEMS)[number]["key"]): boolean => {
    if (key === "threads") {
      return location.pathname === "/" || location.pathname.startsWith("/threads");
    }
    return location.pathname.startsWith(`/${key}`);
  };

  function startRename(thread: Thread) {
    setRenamingId(thread.id);
    setRenameDraft(thread.title);
  }

  function submitRename(event: FormEvent<HTMLFormElement>, thread: Thread) {
    event.preventDefault();
    const title = renameDraft.trim();
    if (!title) {
      toast.error("Thread name cannot be empty.");
      return;
    }
    if (title === thread.title) {
      setRenamingId(null);
      return;
    }
    renameMutation.mutate({ threadId: thread.id, title });
  }

  const filtered = filterThreads(threads, search);
  const groups = groupThreadsByProject(filtered);

  return (
    <aside className={styles.sidebar} aria-label="Sidebar">
      <div className={styles.brand}>
        <span className={styles.brandMark} aria-hidden="true">
          3
        </span>
        <div>
          <div className={styles.brandName}>3PIN</div>
          <div className={styles.brandTagline}>Local agent control room</div>
        </div>
      </div>

      <nav className={styles.nav} aria-label="Primary">
        {NAV_ITEMS.map((item) => {
          const active = navActive(item.key);
          return (
            <Link
              key={item.key}
              to={item.to}
              className={
                active
                  ? `${styles.navLink} ${styles.navLinkActive}`
                  : styles.navLink
              }
              aria-current={active ? "page" : undefined}
            >
              {item.label}
            </Link>
          );
        })}
      </nav>

      <NewThreadButton className={styles.newThread} />

      <div className={styles.threadsSection}>
        <label htmlFor="thread-search" className={styles.sectionLabel}>
          Threads
        </label>
        <input
          id="thread-search"
          type="search"
          className={styles.search}
          placeholder="Filter by thread name"
          aria-label="Search threads"
          value={search}
          onChange={(event) => setSearch(event.target.value)}
        />

        {threadsQuery.isPending ? (
          <p className={styles.emptyCaption}>Loading threads…</p>
        ) : null}

        {threadsQuery.isError ? (
          <div className={styles.queryError} role="alert">
            <p>{errorMessage(threadsQuery.error)}</p>
            <button
              type="button"
              className={styles.smallButton}
              onClick={() => {
                void threadsQuery.refetch();
              }}
            >
              Retry
            </button>
          </div>
        ) : null}

        {threadsQuery.isSuccess && threads.length === 0 ? (
          <p className={styles.emptyCaption}>
            No threads yet. Click + New thread to start.
          </p>
        ) : null}

        {threadsQuery.isSuccess && threads.length > 0 && groups.length === 0 ? (
          <p className={styles.emptyCaption}>No matching threads.</p>
        ) : null}

        {groups.map((group) => (
          <section
            key={group.key}
            className={styles.group}
            aria-label={`Project ${group.path}`}
          >
            <h3 className={styles.groupHeader} title={group.path}>
              <span className={styles.groupName}>{group.label}</span>
              <span className={styles.groupCount}>{group.threads.length}</span>
            </h3>
            <ul className={styles.threadList}>
              {group.threads.map((thread) => {
                const active = thread.id === activeThreadId;
                const running = thread.status === "running";
                return (
                  <li key={thread.id}>
                    {renamingId === thread.id ? (
                      <form
                        className={styles.renameForm}
                        onSubmit={(event) => submitRename(event, thread)}
                      >
                        <input
                          className={styles.renameInput}
                          aria-label={`Rename ${thread.title}`}
                          value={renameDraft}
                          maxLength={200}
                          autoFocus
                          disabled={renameMutation.isPending}
                          onChange={(event) =>
                            setRenameDraft(event.target.value)
                          }
                        />
                        <button
                          type="submit"
                          className={`${styles.smallButton} ${styles.smallPrimary}`}
                          disabled={renameMutation.isPending}
                        >
                          {renameMutation.isPending ? "Saving…" : "Save"}
                        </button>
                        <button
                          type="button"
                          className={styles.smallButton}
                          disabled={renameMutation.isPending}
                          onClick={() => setRenamingId(null)}
                        >
                          Cancel
                        </button>
                      </form>
                    ) : (
                      <div
                        className={`${styles.threadRow} ${
                          active ? styles.threadRowActive : ""
                        }`}
                      >
                        <Link
                          to={`/threads/${encodeURIComponent(thread.id)}`}
                          className={styles.threadLink}
                          aria-current={active ? "page" : undefined}
                          title={thread.title}
                        >
                          <span className={styles.threadTitle}>
                            {thread.title}
                          </span>
                          <span
                            className={styles.threadStatus}
                            data-status={thread.status}
                            title={thread.status}
                            aria-label={`Status: ${thread.status}`}
                          />
                        </Link>
                        <div className={styles.threadActions}>
                          <button
                            type="button"
                            className={styles.actionButton}
                            aria-label={`Rename ${thread.title}`}
                            title="Rename thread"
                            disabled={running}
                            onClick={() => startRename(thread)}
                          >
                            Rename
                          </button>
                          <button
                            type="button"
                            className={styles.actionButton}
                            aria-label={`Delete ${thread.title}`}
                            title="Delete thread"
                            disabled={running}
                            onClick={() => setDeletingThread(thread)}
                          >
                            Delete
                          </button>
                        </div>
                      </div>
                    )}
                  </li>
                );
              })}
            </ul>
          </section>
        ))}
      </div>

      <div className={styles.sidebarFooter}>
        <span className={styles.sidebarNote}>
          Loopback only · 127.0.0.1
        </span>
      </div>

      {deletingThread ? (
        <ConfirmDialog
          title="Delete thread?"
          confirmLabel="Confirm delete"
          busy={deleteMutation.isPending}
          onConfirm={() => deleteMutation.mutate(deletingThread.id)}
          onCancel={() => setDeletingThread(null)}
        >
          <p>
            Delete <strong>{deletingThread.title}</strong> and its messages? This
            cannot be undone. A managed worktree is removed only when clean;
            uncommitted changes block deletion.
          </p>
        </ConfirmDialog>
      ) : null}
    </aside>
  );
}
