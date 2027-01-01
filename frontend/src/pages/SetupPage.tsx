import { useConfigQuery, useHealthQuery } from "../api/queries";
import common from "../styles/common.module.css";

export function SetupPage() {
  const config = useConfigQuery();
  const health = useHealthQuery();
  const roots = config.data?.allowed_workspace_roots ?? [];
  const broadWarnings = config.data?.broad_root_warnings ?? [];

  return (
    <section aria-labelledby="setup-title">
      <header className={common.pageHeader}>
        <h1 id="setup-title">Setup</h1>
        <p className={common.muted}>
          Local backend and workspace readiness for this 3PIN instance.
        </p>
      </header>
      <div className={common.cardGrid}>
        <article className={common.card}>
          <h2>Backend health</h2>
          {health.isPending ? <p>Checking context…</p> : null}
          {health.isError ? <p>Backend is unreachable.</p> : null}
          {health.data ? (
            <dl className={common.details}>
              <div className={common.detailsRow}>
                <dt>Status</dt>
                <dd>{health.data.status}</dd>
              </div>
              <div className={common.detailsRow}>
                <dt>Storage</dt>
                <dd>
                  {health.data.storage} ({health.data.storage_backend})
                </dd>
              </div>
            </dl>
          ) : null}
        </article>
        <article className={common.card}>
          <h2>Allowed workspace roots</h2>
          {config.isPending ? <p>Loading config…</p> : null}
          {config.data && roots.length > 0 ? (
            <ul className={common.rootList}>
              {roots.map((root) => (
                <li key={root}>
                  <code>{root}</code>
                </li>
              ))}
            </ul>
          ) : (
            <p className={common.muted}>
              No allowed workspace folders are configured yet. Complete setup
              before starting an agent.
            </p>
          )}
          {broadWarnings.length > 0 ? (
            <div className={`${common.notice} ${common.warning}`}>
              {broadWarnings.join(" ")}
            </div>
          ) : null}
        </article>
      </div>
    </section>
  );
}
