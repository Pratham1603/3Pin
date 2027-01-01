# Learnings

Add a short entry at the end of each completed phase.

## Phase N — <name>

- **What changed:**
- **Bugs found:**
- **What a learner should understand:**

## Phase 0 — Baseline and contributor docs

- **What changed:** Added root contributor instructions and templates for phase learnings and decisions.
- **Bugs found:** The sandbox cannot write pytest's default temp directory. With temp paths moved into the workspace, two ACP approval timing tests failed; 72 passed and 2 integration tests skipped.
- **What a learner should understand:** Pytest setup errors can come from the environment, while later assertion failures still need to be reported separately.

## Phase 1 — Stability and safety gaps

- **What changed:** Startup now stops persisted runs left active by a restart; API docs use the configured bearer token; broad workspace roots warn at startup; the sandbox example and active-run UI hint are documented.
- **Bugs found:** The repository's `list` method shadowed the built-in annotation name for the recovery method; postponed annotations fixed the import-time error.
- **What a learner should understand:** Persisted run state can outlive its process, so startup must reconcile it with the new process's empty in-memory run table.

## Phase 2 — Follow-up messages that remember context

- **What changed:** Threads store ACP session IDs, OpenCode reconnects with `session/resume`, and users can clear a thread's saved session from the sidebar.
- **Bugs found:** The fake ACP agent needed `ResumeSessionResponse` imported from `acp.schema`; the SDK does not export it from the package root.
- **What a learner should understand:** `session/resume` restores agent context without replaying transcript updates, while 3PIN continues to display its MongoDB message history.

## Phase 3 — Model picker

- **What changed:** Threads save a selected model, the sidebar loads choices from the agent's session, and ACP runs apply the choice with `session/set_config_option`.
- **Bugs found:** OpenCode ignored a model passed in `session/new` `configOptions`; the explicit config call changed and returned the selected value.
- **What a learner should understand:** A model list in a session response proves which values are available, while a successful config response proves which value the agent actually applied.

## Phase 4 — Everyday thread features

- **What changed:** Added thread rename and confirmed deletion, bounded thread listing with sidebar search, and regression coverage for Markdown messages and live usage captions.
- **Bugs found:** No additional defects; the existing renderer already supported Markdown and mapped usage events to status captions, so tests now protect that behavior.
- **What a learner should understand:** A feature can already exist in the UI and still need a regression test; destructive thread deletion must clean up related messages and event stream data together.

## Phase 5 — Better review

- **What changed:** The Changes tab previews bounded untracked text files, and edit approval cards show the captured ACP diff when available.
- **Bugs found:** A vague edit prompt triggered a permission request for a read-only directory listing first; a direct edit prompt captured the actual edit fields needed by the preview.
- **What a learner should understand:** Inspect permission request fixtures before designing a preview; agent-provided diff and content fields are the evidence for what will change.

## Phase 6 — Agent readiness

- **What changed:** Added `/agents/status` and a Setup tab for installed version, sign-in guidance, and work-test state.
- **Bugs found:** The Setup tab must remain available before any thread exists; the app now renders it in the empty state too.
- **What a learner should understand:** An installed CLI and sign-in guidance do not prove an agent can complete a project task; this page labels the work check as not tested until a sandbox run is performed.

## Phase 7 — Isolated thread worktrees

- **What changed:** Added optional managed Git worktrees per thread, pinned source paths, base-commit diffs, dirty-worktree deletion protection, and sidebar indicators. Documented `WORKTREE_ROOT` setup and shared-folder fallback behavior.
- **Bugs found:** Windows startup can take longer than the original approval test's 2.5-second poll window; increasing it to 5 seconds made the existing API test reliable in the full suite.
- **What a learner should understand:** Worktrees isolate edits but do not eliminate the need to preserve user changes. Clean source state gives each thread a reproducible base; dirty output must stay available for review.

## Phase 8 — Reconcile, stabilize, and CI

- **What changed:** Broadened workspace warnings, raised test-only waits for slow Windows ACP startup, anonymized captured local paths with a reusable fixture script, and added a minimal Ubuntu CI workflow.
- **Bugs found:** OpenCode's debug command failed before printing permission rules with `no such column: project_id`; no permission setting was changed. The Docker history shows `agenthub-*` names were replaced by `3pin-*` during the app rename.
- **What a learner should understand:** Keep captured protocol behavior intact while replacing private filesystem roots. Test-only readiness waits can absorb slow process startup without changing the application's timeout behavior.

## Phase 9 — Local-first SQLite storage

- **What changed:** Replaced runtime MongoDB and Redis with a standard-library SQLite store (`backend/app/db/sqlite.py`, WAL mode) for threads, messages, and bounded per-thread events. Removed Mongo/Redis modules, environment settings, dependencies, and Docker Compose; added an optional read-only one-time Mongo importer (`scripts/migrate_mongo_to_sqlite.py`) that copies only threads and messages. `/health` now reports `storage`, `storage_backend`, and `status`. Tests run on temporary SQLite files, including a writer/poller concurrency test.
- **Bugs found:** The existing Pydantic settings field needed `populate_by_name` so tests and callers can pass `data_dir` while `THREE_PIN_DATA_DIR` still works through its alias. Event retention needed to keep the newest 5,000 rows by sequence while leaving old cursors harmless. The old in-memory Mongo/Redis test doubles could not validate real SQLite locking or cursor behavior, so repository and API tests now exercise the actual database file.
- **What a learner should understand:** WAL plus `BEGIN IMMEDIATE` lets a SQLite writer and a polling reader share one local file without losing events. Keeping the cursor as an opaque `e1:<seq>` string preserves the existing API/UI contract. SQLite does not need Docker, and migrating data is separate from the runtime dependency graph.

## Phase 10 — One-command launcher and first-run wizard

- **What changed:** Added `3pin` / `python -m backend` launcher that starts the backend and Streamlit on free `127.0.0.1` ports, waits for `/health`, opens the browser (`--no-browser` skips), writes rotating logs under `<data-dir>/logs/`, and cleans up children on Ctrl+C (Windows-safe, no `shell=True`). Each launch uses a random API token passed through environment variables only. Added the first-run wizard and protected `GET`/`PUT /config` that persist allowed folders to `<data-dir>/config.json` with broad-root warnings and the existing agent readiness checks.
- **Bugs found:** A Streamlit form text area only submits its value when the form is submitted, so `AppTest` must set the value before clicking the form submit button rather than rerunning in between. The launcher became visible in the existing UI tests only after fake clients implemented the new `/config` calls. The initial launcher test's health stub was too narrow for the `/health` URL check.
- **What a learner should understand:** Passing secrets through the environment keeps them out of process listings and commands, while logs should contain only fixed startup messages. Confirming broad roots via an extra API field creates an explicit acknowledgement step without changing workspace validation.

## Phase 11 — Antigravity CLI adapter (second real ACP agent)

- **What changed:** Registered Antigravity CLI (`agy acp --process-per-session`) with real captured fixtures for text, read-only tools, and command permission approve/decline; added replay and setup-readiness tests, Setup-tab login guidance, capture script `--command`/`--arg` support for pre-registration captures, and README/AGENTS contributor guidance.
- **Bugs found:** Antigravity's permission requests use `optionId` `allow`/`deny` with `allow_once`/`reject_once` kinds and `rawInput.CommandLine` instead of OpenCode's `command`; the existing option-kind filter maps them to one-time approve/reject and the captured title still shows the full command. The edit capture showed Antigravity's default CLI mode auto-approving workspace `write_file` edits (only the shell command prompted), so `supports_approvals` covers the captured command requests but does not imply every edit prompts. Model selection and resume stayed off because no capture exercised `session/set_config_option` or `session/resume`.
- **What a learner should understand:** Permission capability evidence is specific to the tool types in the capture; a command permission round-trip proves one-time option handling, not that workspace edits will ask. Check captured request traffic before enabling model selection or resume, and keep an agent's global permission settings outside 3PIN.

## Phase 12 - Run traces, Runs page, evals, and OpenTelemetry proposal

- **What changed:** Added persisted run traces (`runs` SQLite table, schema v2), startup recovery for interrupted runs, ACP `PromptResponse.usage` capture into `DONE` metadata, protected `/runs` list/detail/export endpoints, a Streamlit **Runs** page with timeline/tool-call summaries/JSON download, an offline `evals/` package with sample tasks, harness, checks, explicit one-time eval permission policy, and CLI, plus tests and an OpenTelemetry proposal document.
- **Bugs found:** Approval payload building only looked for rawInput `command`/`filePath`-style keys, while captured Antigravity traffic uses `CommandLine` and `Path`; both were added using observed fixture fields. Windows denied local symlink creation in the symlink-escape policy test, so that test skips only when the platform cannot create symlinks while CI on Ubuntu exercises it. Results need atomic writes to avoid partial JSON files, and eval temp repository cleanup must remove only the `mkdtemp` folder created by the harness inside the allowed root.
- **What a learner should understand:** A run trace is a durable projection of event metadata rather than a replacement for the bounded thread event stream; token usage is only recorded when the protocol actually provides it. The eval permission hook must be attached to one adapter instance and decide each request independently, because a policy object shared through settings, env, or UI could turn into a de facto persistent allow rule. An eval policy governs only permission requests the agent chooses to send, not internal sandbox behavior.

## Phase 13 - Frontend foundation, canonical API, sessions, and SSE

- **What changed:** Added the Vite + React 19 + strict TypeScript skeleton under `frontend/` (CSS Modules with light/dark design tokens, React Router v7 shell with Threads/Runs/Setup routes, TanStack Query health/config checks, bootstrap fragment exchange and manual token connect screen, Vitest + Testing Library + MSW tests). Moved canonical routes under `/api` while keeping hidden unprefixed aliases for the Streamlit transition UI and serving the built SPA from `frontend/dist` under `/app/`. Added one-time launcher bootstrap codes passed only to the backend child, in-memory 12-hour session cookies (`HttpOnly`, `SameSite=Strict`), strict Host/Origin/CORS/security-header middleware, an SSE events endpoint with `after`/`Last-Event-ID` cursor precedence and heartbeats, a deterministic OpenAPI export plus generated `src/api/schema.d.ts`, and a Node 22 CI job with an OpenAPI type drift check.
- **Bugs found:** `SessionExchangeRequest` as a required FastAPI body made Bearer-token exchanges without a JSON body fail with 422; making the payload optional fixed the manual connect flow. Host/Origin checks broke existing tests that used the implicit `http://test` base URL, so test clients now use `http://127.0.0.1:8000` (or an allowed port). Vite dev proxy needs `changeOrigin: true` and `THREE_PIN_DEV_ORIGINS=http://127.0.0.1:5173` so loopback Host validation passes while the browser Origin stays the dev server. `typescript@7` conflicted with `openapi-typescript`'s `^5.x` peer range, so the project pins TypeScript 5.9.x. Session cookies require an explicit Origin on state-changing requests, and the SSE route must keep `Cache-Control: no-cache` instead of the middleware's default `no-store`.
- **What a learner should understand:** Keep browser bootstrap secrets in the URL fragment (never query strings) and strip them before rendering; exchange them once for an HttpOnly cookie so JavaScript can never read the session credential. A separate launcher-generated code keeps the long-lived API token out of the browser URL and out of the Streamlit child environment. Strict Host, Origin, CSP, and cache policies are easiest to enforce in one outer ASGI middleware, but tests and dev proxies must speak the same loopback origin contract. SSE streams reuse the durable `e1:<seq>` cursor and wake on in-process notifications, while the polling endpoint stays compatible. Generated TypeScript types should be checked in and drift-tested in CI rather than maintained by hand.

## Phase 14 - Core screens parity with Streamlit

- **What changed:** Added React core screens on the existing `/api` routes with no backend changes: project-grouped sidebar threads with search/rename/confirmed delete/new thread, main-thread agent/model/folder settings with worktree notices and New conversation, and a SSE chat view with sanitized Markdown and syntax highlighting, collapsed Thinking, tool steps, status pill, Stop, resumed-context/context-usage/permission captions, final token-usage caption, empty/loading/not-found states, and error toasts. Permission approvals and the Changes tab remain deferred; permission requests render as read-only captions. The Streamlit UI was left unchanged.
- **Bugs found:** React hooks lint rejected synchronously resetting the workspace draft in an effect, so the draft now records the workspace it was based on and falls back when the thread changes. `Composer` initially had an unused assignment when preserving a failed send's draft, fixed while keeping the text. Final token usage needed to be cleared when starting a new conversation. Tests had to account for the stream replaying stored events and for `ThreadSettings`/`ChatView` sharing cache updates.
- **What a learner should understand:** An SSE stream opened without a cursor replays bounded stored events, so the client must filter to the active `run_id` and dedupe event IDs; it should refetch thread detail on `DONE` because the backend holds `DONE` until SQLite stores the final message and status. Sanitize Markdown before syntax highlighting and skip raw HTML. Keep deferred permissions read-only rather than adding an interactive or always-allow path.

## Phase 15 - Approvals and review

- **What changed:** Added React interactive approval cards, pending-approval notifications and a browser tab title prefix `(1)`, and a thread-level **Chat / Changes** tab with per-file unified diffs, optional side-by-side rendering, untracked previews/skips, worktree metadata, and **Refresh**. The cards show tool kind, full command or path, a risk label derived only from captured fields, captured edit previews, and **Raw details**. Approve/Decline are one-time and both disable immediately. No backend, API, model, or `ui/` changes were needed.
- **Bugs found:** Approval summaries that repeated the full command were also being rendered as a separate action description until descriptions were deduped against both the title and command. The unified-diff parser needed explicit state narrowing for hunk/file transitions, and the test QueryClient's `gcTime: 0` evicted an unobserved cached thread before a standalone card assertion, so cache removal is covered through the thread-page integration test instead. The React Query invalidation on `permission_request` is safe because the backend persists pending approval before pushing the SSE event.
- **What a learner should understand:** One-time approval UI should lock both choices synchronously on click and rely on the existing request endpoint rather than adding an always-allow option. Derive risk labels and previews strictly from captured tool kinds and `raw_details` so the UI never guesses about an action. A client-side diff parser can provide per-file review without a new dependency, but needs tests for multi-file, binary, no-newline, and paired side-by-side cases. Keep diff refresh manual plus invalidated on `DONE`.
