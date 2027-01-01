import { Link } from "react-router-dom";

import { errorMessage } from "../api/client";
import { useThreadsQuery } from "../api/queries";
import { NewThreadButton } from "../components/NewThreadButton";
import common from "../styles/common.module.css";

export function ThreadsPage() {
  const threadsQuery = useThreadsQuery();
  const threads = threadsQuery.data ?? [];

  return (
    <section aria-labelledby="threads-title">
      <header className={common.pageHeader}>
        <h1 id="threads-title">Threads</h1>
        <p className={common.muted}>
          Choose a thread from the sidebar or start a new conversation.
        </p>
      </header>

      {threadsQuery.isPending ? (
        <div className={`${common.card} ${common.emptyState}`}>
          <p role="status">Loading threads…</p>
        </div>
      ) : null}

      {threadsQuery.isError ? (
        <div
          className={`${common.card} ${common.emptyState}`}
          role="alert"
        >
          <p className={common.formError}>
            {errorMessage(threadsQuery.error)}
          </p>
          <button
            type="button"
            className={`${common.button} ${common.primary}`}
            onClick={() => {
              void threadsQuery.refetch();
            }}
          >
            Retry
          </button>
        </div>
      ) : null}

      {threadsQuery.isSuccess && threads.length === 0 ? (
        <div className={`${common.card} ${common.emptyState}`}>
          <h2>No threads yet</h2>
          <p className={common.muted}>
            Start a thread to pick an agent, a project folder, and send your
            first message. Streamlit remains available during the transition.
          </p>
          <div className={common.notice}>
            <NewThreadButton />
          </div>
        </div>
      ) : null}

      {threadsQuery.isSuccess && threads.length > 0 ? (
        <div className={`${common.card} ${common.emptyState}`}>
          <p>
            Select a thread in the sidebar to open its chat, or create a new
            one. The existing Streamlit UI also remains available during the
            transition.
          </p>
        </div>
      ) : null}
    </section>
  );
}

export function RunsPage() {
  return (
    <section aria-labelledby="runs-title">
      <header className={common.pageHeader}>
        <h1 id="runs-title">Runs</h1>
        <p className={common.muted}>
          Run summaries, timelines, and JSON export arrive in the next frontend
          phase.
        </p>
      </header>
      <div className={`${common.card} ${common.emptyState}`}>
        <p>No run traces are rendered in the new shell yet.</p>
      </div>
    </section>
  );
}

export function ThreadNotFoundPage() {
  return (
    <section aria-labelledby="thread-not-found-title">
      <header className={common.pageHeader}>
        <h1 id="thread-not-found-title">Thread not found</h1>
        <p className={common.muted}>
          This thread no longer exists or could not be found.
        </p>
      </header>
      <div className={`${common.card} ${common.emptyState}`}>
        <Link className={`${common.button} ${common.primary}`} to="/">
          Back to threads
        </Link>
      </div>
    </section>
  );
}

export function NotFoundPage() {
  return (
    <section aria-labelledby="not-found-title">
      <header className={common.pageHeader}>
        <h1 id="not-found-title">Page not found</h1>
        <p className={common.muted}>
          That route does not exist in the 3PIN UI.
        </p>
      </header>
      <div className={`${common.card} ${common.emptyState}`}>
        <Link className={`${common.button} ${common.primary}`} to="/">
          Back to threads
        </Link>
      </div>
    </section>
  );
}
