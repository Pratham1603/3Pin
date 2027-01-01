# Decisions

Add a short entry at the end of each completed phase.

## Phase N — <name>

- **Decision:**
- **Why:**

## Phase 0 — Baseline and contributor docs

- **Decision:** Keep the existing Streamlit, FastAPI, MongoDB, Redis, and ACP adapter design; document its safety boundaries and phase workflow in the repository.
- **Why:** The project already works and the improvement plan explicitly calls for incremental, reviewable changes that preserve its current stack.

## Phase 1 — Stability and safety gaps

- **Decision:** Keep OpenCode's current 3PIN process override for edit and bash. The audit showed a wildcard allow, broad read allow, and allow entries for question and plan entry; propose a process-only wildcard `ask` default while retaining edit/bash `ask`. Do not change the setting until the user approves.
- **Why:** The explicit ask rules protect edits and shell commands, but the reported wildcard allow leaves other permission classes permissive. A wildcard ask default narrows that behavior while preserving an approval path.

## Phase 2 — Follow-up messages that remember context

- **Decision:** Use ACP `session/resume` when the agent advertises it and the thread has a saved session ID. Fall back to a new session when resume is unavailable or fails. Keep transcript messages in MongoDB and clear only the stored agent session for “New conversation.”
- **Why:** ACP `session/load` replays prior updates, while `session/resume` reconnects without replay. The existing transcript already comes from MongoDB, so replay would duplicate visible history.

## Phase 3 — Model picker

- **Decision:** Fetch model choices from a short ACP session for the validated thread workspace, save the choice in `AgentSettings.model`, and set it after session creation or resume.
- **Why:** OpenCode returned the default model after an initial `configOptions` request, but `session/set_config_option` returned the requested model as current. The setting therefore uses the behavior verified in the real capture.

## Phase 4 — Everyday thread features

- **Decision:** Keep thread search local to the latest bounded API result (default 100, maximum 500), and require a second explicit UI action before deleting a thread. Reject deletion while its run is active.
- **Why:** Bounded results keep sidebar loading predictable; confirmation reduces accidental loss, while refusing active-run deletion avoids removing state that the runner is still using.

## Phase 5 — Better review

- **Decision:** Read untracked previews only from resolved paths inside the validated workspace, cap each file at 100 KB, and preview only UTF-8 text. For edit approvals, display the captured `rawInput.diff` and fall back to captured diff content blocks; show a note when neither is present.
- **Why:** The preview remains read-only and bounded, while approval details come only from fields verified in a real OpenCode request. The adapter continues exposing only once/reject decisions.

## Phase 6 — Agent readiness

- **Decision:** Check CLI presence and `--version` with a 15-second timeout; show sign-in as unknown for CLI agents with a terminal hint. Keep Works as not tested and omit a live test button.
- **Why:** 3PIN can report installation without invoking auth flows or starting an agent run. A live test needs a deliberate sandbox run, so the page does not imply that installation proves task readiness.

## Phase 7 — Isolated thread worktrees

- **Decision:** Enable worktrees only when `WORKTREE_ROOT` is explicitly configured. Require a clean source Git repository and a managed root inside `ALLOWED_WORKSPACE_ROOTS` but outside the source repository. Keep non-Git and unborn repositories in the shared folder with a visible notice; block thread deletion when its worktree is dirty.
- **Why:** Explicit configuration keeps current installs on their existing shared-folder behavior. Requiring a clean source gives each branch a clear starting commit, and preserving dirty worktrees avoids silently discarding agent changes.

## Phase 8 — Reconcile, stabilize, and CI

- **Decision:** Keep `3pin-mongo` and `3pin-redis` as the current Compose names; do not remove older `agenthub-*` containers automatically. Warn on filesystem, home, project, and project-ancestor workspace roots. Add Ubuntu 24.04 CI with read-only repository permission and SHA-pinned actions. Keep the OpenCode permission override unchanged pending a fresh successful CLI audit.
- **Why:** The Compose history confirms the names changed during the AgentHub-to-3PIN rename, while Docker does not remove old named containers on its own. A fresh permission report is needed before changing inherited OpenCode rules.

## Phase 9 — Local-first SQLite storage

- **Decision:** Make SQLite the only runtime store using standard-library `sqlite3` via `asyncio.to_thread` (no new runtime dependency), with WAL mode, `BEGIN IMMEDIATE` writes, one local database file in the data directory (`%APPDATA%\3PIN` on Windows, overridable with `THREE_PIN_DATA_DIR`), and 5,000 retained events per thread. Keep the event cursor opaque (`e1:<seq>`). Remove MongoDB, Redis, and Docker Compose from runtime/configuration; keep an optional one-time read-only Mongo importer for threads and messages only, with PyMongo as an optional `migration` extra. Do not migrate Redis events.
- **Why:** The goal is a local-first app that runs without Docker or external services. Standard-library SQLite adds no runtime dependency, WAL allows the UI poller to read while a run writes, and keeping the cursor opaque preserves the API/UI contract. An optional importer protects legacy transcript data without carrying MongoDB/Redis into normal installs.

## Phase 10 — One-command launcher and first-run wizard

- **Decision:** Add `3pin` and `python -m backend` entry points that spawn `uvicorn` and `streamlit` directly with `shell=False` on `127.0.0.1`, passing a random per-launch token via `API_TOKEN`/`THREE_PIN_API_TOKEN` and the API URL via `THREE_PIN_API_URL`. Store first-run allowed folders in `<data-dir>/config.json` (never in the repo), let the launcher pass `[]` when unconfigured, and render the wizard in Streamlit reusing the Phase 6 agent checks. Broad root choices require explicit confirmation before `/config` saves them.
- **Why:** A single local command lowers setup friction without adding a new runtime dependency or weakening loopback/token boundaries. Environment-only tokens avoid leaking into process listings or command lines, and keeping config in the data directory separate from `.env` ensures first-run setup never touches the repository. Confirmation makes broad roots deliberate while preserving existing workspace validation.

## Phase 11 — Antigravity CLI adapter (second real ACP agent)

- **Decision:** Register Antigravity CLI (`antigravity`) with the verified command `agy` and args `["acp", "--process-per-session"]` from the official ACP Registry entry and `agy acp --help`. Enable streaming and approvals only from real captures (Antigravity sends `session/request_permission` for `run_command` execute calls with `allow_once`/`reject_once` options `allow`/`deny`), keep the generic ACP stop path, and leave model selection and session resume disabled until real captures prove `session/set_config_option` and `session/resume`. Add no per-process environment overrides for Antigravity. Extend `scripts/capture_acp_session.py` with `--command`/`--arg` for pre-registration captures and apply `OPENCODE_PERMISSION` only to OpenCode. Add Setup-tab guidance (`agy acp --login`) without invoking auth.
- **Why:** Captured behavior avoids inventing CLI flags, ACP fields, or capabilities. The command permission fixture proves one-time option filtering and full-command display with Antigravity's `allow`/`deny` IDs, while the edit capture shows Antigravity's default mode auto-approving workspace `write_file` edits (only the shell command prompted). Enabling approvals therefore surfaces command requests without claiming edits are gated; README guidance tells users to keep workspaces disposable or add `write_file(*)` to their own `ask` rules. Leaving model selection and resume off follows the rule that only captured protocol traffic proves those capabilities.

## Phase 12 - Run traces, Runs page, evals, and OpenTelemetry proposal

- **Decision:** Persist one `RunRecord` per agent run in a new SQLite `runs` table (timeline events with timestamps/elapsed times, derived tool-call latencies, outcome, stop reason, and ACP `PromptResponse.usage` when present) and expose protected `GET /runs`, `GET /runs/{run_id}`, and `GET /runs/{run_id}/export` endpoints plus a Streamlit **Runs** page. Add an offline `evals/` harness with task folders (`task.json` + `template/`), harness-run checks (`file_exists`, `file_contains`, fixed-allowlist `command_exit_code` with `shell=False`), temp Git repos under an allowed root, result JSON under `<data-dir>/evals/results/`, and a CLI (`--agent`, `--list`, `--compare`). Real-agent eval runs use an internal `EvalPermissionPolicy` passed directly to a fresh `AcpAdapter`; each permission request is decided independently with one-time `allow_once`/`reject_once` only, edit/write approved only when all targets resolve inside the temp repo, execute approved only for exact `allowed_commands` matches with shell metacharacters rejected, all other kinds denied, and every decision emitted as a trace status event. Keep OpenTelemetry as a proposal document only and add no runtime dependency.
- **Why:** Run traces make latency, tool activity, and token use inspectable/exportable without changing live event retention. The eval permission mode is deliberately narrow and internal so CI can run FakeAdapter tasks safely and real agents run only when the user starts them on disposable repos; it cannot become a persistent or UI-exposed always-allow path. OTel needs an explicit dependency decision before any exporter code is added.

## Phase 13 - Frontend foundation, canonical API, sessions, and SSE

- **Decision:** Use Vite + React 19 + strict TypeScript with npm and a committed lockfile, CSS Modules with CSS custom-property tokens for light/dark themes, React Router v7 (`createBrowserRouter`, basename `/app`), TanStack Query, and Vitest + Testing Library + user-event + MSW; defer Playwright. Serve the SPA from `frontend/dist` under `/app/` while Streamlit remains spawned during transition, and make `/api/*` canonical with hidden unprefixed compatibility aliases. Generate OpenAPI types deterministically with `scripts/export_openapi.py` + `openapi-typescript` into committed `frontend/src/api/schema.d.ts` and fail CI on drift. Exchange a one-time launcher bootstrap code (or manual Bearer token) at `POST /api/session` for an in-memory 12-hour `HttpOnly`, `SameSite=Strict` cookie; launcher opens `/app/#bootstrap=<code>` only when the frontend is built, logs/prints URLs without the fragment, and passes the bootstrap code only to the backend child. Enforce loopback Host validation, exact Origin/CORS allowlisting (`THREE_PIN_DEV_ORIGINS` loopback-only), cookie-auth Origin requirements, CSP/security headers, and no-store cache policy in a single HTTP middleware. Add SSE `GET /api/threads/{thread_id}/events/stream` with `Last-Event-ID` precedence over `after`, `event: agent`, `id: e1:<seq>`, heartbeats, and runner event notifications; keep polling unchanged. Add a Node 22 CI job for lint/typecheck/tests/build/OpenAPI drift; backend tests stay Node-free.
- **Why:** A typed frontend skeleton with stable generated API types and explicit design tokens gives later UI phases a safe base without rebuilding backend layers. A one-time fragment code exchanged for an HttpOnly cookie avoids putting bearer tokens in query strings or browser storage while supporting EventSource cookie auth. Hidden legacy aliases and dual launcher fallback keep the existing Streamlit UI usable until removal. Single-point Host/Origin/CSP middleware is easier to audit and test than per-route checks, and SSE reduces polling latency without changing durable cursor semantics or breaking existing clients.

## Phase 14 - Core screens parity with Streamlit

- **Decision:** Build the React sidebar, thread settings, and chat screens against the existing `/api` routes with no backend or `ui/` changes. Keep agent/model/project-folder controls and New conversation in the thread workspace, lock them while a run is active or the workspace is a managed worktree, and reuse Streamlit's running/delete locks. Render assistant and live text with `react-markdown`, `remark-gfm`, `rehype-sanitize`, and `rehype-highlight` while skipping raw HTML. Subscribe to SSE only for the active `run_id`, filter and dedupe by event ID, and refetch thread detail/list on `DONE`. Show resumed-context, usage, and permission events as captions; defer interactive approval cards and the Changes tab, and keep the Streamlit UI available for them.
- **Why:** Reusing the established API preserves session, SSE, workspace, and run-lock security semantics while bringing core chat parity to the React shell. Sanitizing before highlighting keeps model output safe without losing code formatting. Keeping deferred permissions read-only avoids introducing an incomplete approval path or any persistent allow behavior; the Streamlit UI remains the fallback until those features are implemented deliberately.

## Phase 15 - Approvals and review

- **Decision:** Implement approvals and review entirely in the React frontend using the existing `POST /api/threads/{id}/approvals` and `GET /api/threads/{id}/diff` routes, with no backend model/endpoint changes and no `ui/` edits. Derive risk labels and command/path/edit-preview details only from captured permission fields, show **Raw details**, and keep **Approve** / **Decline** one-time with both buttons disabled immediately after either click and no always-allow path. Show an in-app toast and prefix the browser title with `(1)` while the active thread awaits approval, refresh thread detail/list on SSE `permission_request` events, and invalidate the diff query on `DONE`. Place **Chat / Changes** tabs at the thread level; render per-file unified diffs by default with a client-side side-by-side option, untracked previews/skip reasons, worktree metadata, and **Refresh**.
- **Why:** The existing backend already persists pending approvals before emitting SSE and returns bounded read-only changes plus untracked previews, so the React UI can reach parity with Streamlit without expanding the API or weakening one-time approval semantics. Restricting labels and previews to captured fields avoids speculative parsing. A small local diff parser and optional side-by-side table add review usability without new dependencies, while keeping unified diffs as the reliable baseline.
