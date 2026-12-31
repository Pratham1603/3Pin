<div align="center">

<img src="https://github.com/user-attachments/assets/d71fa4ab-b4d3-40c9-aa34-5cd80453c0db" alt="3PIN" width="100%" />

<br/>

# 3PIN

[![CI](https://github.com/Pratham1603/3Pin/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Pratham1603/3Pin/actions/workflows/ci.yml)

A local-first web UI and FastAPI control plane for driving multiple coding-agent CLIs from a single interface using the **Agent Client Protocol (ACP)**. 3PIN does not resell tokens or call model APIs itself—it spawns locally installed, already signed-in agent CLIs via `stdio` subprocesses.

> **Safety Warning:** Coding agents can read files, edit files, and run shell commands inside the thread's project folder.
> - OpenCode is launched with per-process `OPENCODE_PERMISSION={"edit":"ask","bash":"ask"}` (without modifying your global OpenCode config), so file edits and shell commands require an explicit **Approve** (`once`) or **Decline** (`reject`) click in the UI (never "always allow", and unanswered requests time out and decline after 120 seconds).
> - Antigravity CLI is launched with `agy acp --process-per-session`. Its shell-command `session/request_permission` requests use the same **Approve** (`once`) or **Decline** (`reject`) cards, but its default mode auto-approves workspace file edits; keep workspaces disposable and do not rely on approval cards to gate edits.
> - Even with approvals enabled, always use **throwaway or version-controlled repos**, keep `ALLOWED_WORKSPACE_ROOTS` in `.env` as short and specific as possible (for example, `<WORKSPACE>`), and bind the backend to `127.0.0.1`.
> - The backend logs a startup warning if an allowed root is `.` or the 3PIN project folder. This warning does not change workspace validation or prevent startup.
> - While a run is active, the Chat tab shows a **Stop** button and a “Stuck? Stop and retry” hint.

---

## Architecture

```
Streamlit UI (ui/app.py)
   │  REST + 1s st.fragment cursor polling (after=<last_id>)
   ▼
FastAPI Backend (backend/app/main.py)  [optional Bearer auth via API_TOKEN]
   ├── SQLite (WAL, sqlite3 via asyncio.to_thread) ──► threads, messages, bounded events
   │      └── data dir: %APPDATA%\3PIN (Windows) or ~/.local/share/3pin (override THREE_PIN_DATA_DIR)
   ├── AgentRunner                         ──► 1 task/thread, chunk batching, stop/timeout
   ├── GitService                          ──► read-only git diff & untracked files
   └── AgentAdapter / AcpAdapter           ──► subprocesses (shell=False) in workspace
```

---

## Prerequisites

- Python 3.11+
- [`uv`](https://docs.astral.sh/uv/)
- Git
- At least one ACP-compatible coding CLI installed and signed in (for example, OpenCode `1.19.6` or Antigravity CLI `1.5.27`), or use the built-in `FakeAgent` for local development.

---

## Setup

1. Copy `.env.example` to `.env` and configure your allowed workspace roots:
   ```bash
   cp .env.example .env
   ```
2. Install Python dependencies:
   ```bash
   uv sync
   ```

No Docker, MongoDB, or Redis services are needed. 3PIN stores local data in SQLite (WAL mode) in the app data directory; set `THREE_PIN_DATA_DIR` to override it.

### Storage and optional MongoDB import

- Threads, messages, and live events live in `3pin.sqlite3`. Each thread keeps the latest 5,000 events; the event cursor is an opaque string (`e1:<seq>`) used with `after=`.
- `GET /health` reports storage status: `{"status":"ok","storage":"ok","storage_backend":"sqlite"}` (or HTTP 503 with `degraded`/`error` when the database cannot answer).
- If you used an older MongoDB-backed version, copy only threads and messages (not Redis event history) once with:
  ```bash
  uv sync --extra migration
  uv run python scripts/migrate_mongo_to_sqlite.py --help
  ```
  The importer reads MongoDB only, is idempotent for existing IDs, and never migrates Redis events.

---

## Environment Variables

| Variable | Default | Description |
|---|---|---|
| `APP_NAME` | `3PIN` | FastAPI application title. |
| `HOST` | `127.0.0.1` | Bind address for the FastAPI server. |
| `PORT` | `8000` | Port for the FastAPI server. |
| `THREE_PIN_DATA_DIR` | `%APPDATA%\3PIN` on Windows, `~/.local/share/3pin` elsewhere | Local data directory (override with this environment variable; contains `3pin.sqlite3`, `config.json`, and `logs/`). |
| `ALLOWED_WORKSPACE_ROOTS` | `.` | Comma-separated or JSON list of allowed root directories for thread workspaces and git diffs. |
| `WORKTREE_ROOT` | *(empty / off)* | Optional managed folder for isolated per-thread Git worktrees. It must be outside project repositories and inside an `ALLOWED_WORKSPACE_ROOTS` entry. |
| `API_TOKEN` | *(empty / off)* | Optional single bearer token (`Authorization: Bearer <token>`). Off by default for local use. Leave `/health` open. |
| `THREE_PIN_API_URL` | `http://127.0.0.1:8000` | Backend base URL used by the Streamlit UI. |
| `THREE_PIN_API_TOKEN` | *(empty)* | Bearer token sent by the Streamlit UI when `API_TOKEN` is enabled on the backend. |

---

## Run the App

### One-command launch (recommended)

After `uv sync`, start both servers with:

```bash
uv run 3pin
```

`python -m backend` is also supported (for example, `uv run python -m backend`).

- Starts the FastAPI backend and Streamlit UI on free `127.0.0.1` ports, waits for `/health`, and opens the UI in your browser.
- Creates a random API token for each launch and passes it to the child processes through environment variables (never command-line arguments). The UI uses it automatically.
- Writes rotating logs to `<data-dir>/logs/` (`launcher.log`, `backend.log`, `streamlit.log`).
- Supports `--data-dir <path>`, `--port <port>` (backend port; fails clearly if busy), and `--no-browser`.
- Shuts both child processes down cleanly on Ctrl+C, including on Windows.

On the first launch, the UI shows a **first-run setup** screen. No workspace folders are selected by default. Choose one or more existing local folders (broad choices such as a drive root, home folder, `.`, or the 3PIN project require explicit confirmation), and see the same agent readiness checks as the Setup tab. The choices are saved to `<data-dir>/config.json` inside the local data directory, never in the repository. `GET /config` and `PUT /config` expose this setup state and follow the same optional bearer-token protection as other API endpoints.

### Manual launch

1. **Terminal 1 — Start the FastAPI backend:**
   ```bash
   uv run uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
   ```
   Verify health:
   ```bash
   curl http://127.0.0.1:8000/health
   ```

2. **Terminal 2 — Start the Streamlit UI:**
   ```bash
   uv run streamlit run ui/app.py
   ```
   Open [http://localhost:8501](http://localhost:8501) in your browser.

---

## OpenCode Setup

3PIN registers **OpenCode (`1.19.6`)** in [registry.py](backend/app/agents/registry.py) using `opencode acp`:

1. Verify OpenCode is installed and signed in on your machine:
   ```bash
   opencode --version
   opencode acp --help
   ```
   *(Sign in from your own terminal with `opencode auth login` if you have not already.)*
2. Add your sandbox folder to `ALLOWED_WORKSPACE_ROOTS` in `.env` (for example, `ALLOWED_WORKSPACE_ROOTS=<WORKSPACE>`).
3. **Permissions (Approvals):** 3PIN configures OpenCode per-process with `OPENCODE_PERMISSION={"edit":"ask","bash":"ask"}`, leaving your global `~/.config/opencode/` untouched. Every `edit` or `bash` call prompts an interactive **Approve** (`once`) / **Decline** (`reject`) card in the Chat tab (with a 120-second default timeout that auto-declines).
4. Follow-up messages in a thread resume the same OpenCode session when supported. Use **New conversation** in the sidebar to clear that session context while keeping the visible message history.
5. The **Model** dropdown loads the model choices advertised by OpenCode for the thread workspace. Your choice is saved per thread and applied with ACP `session/set_config_option` before each prompt; choose **Agent default** to return to OpenCode's default.

Use the sidebar to search the latest 100 threads, rename the selected thread, or delete it after confirming. Deleting a thread also removes its saved messages and stored events; a running thread must be stopped first. Chat messages support Markdown, and live context usage is shown as a status caption when the agent reports it.

The **Changes** tab shows tracked diffs and previews untracked UTF-8 text files up to 100 KB each; binary, non-UTF-8, unsafe, and oversized files are listed without a content preview. Edit approval cards show the diff supplied by the agent when present, and explain when the request has no preview content. Approval choices remain **Approve once** or **Decline**.

The **Setup** tab checks each registered CLI with its `--version` command and a 15-second timeout. It shows sign-in guidance without running auth commands or storing credentials. **Works** remains **Not tested** until you run the agent in a sandbox thread.

### Isolated thread worktrees

Set `WORKTREE_ROOT` to a dedicated folder and include that folder in `ALLOWED_WORKSPACE_ROOTS` to enable isolated Git workspaces. For example:

```dotenv
ALLOWED_WORKSPACE_ROOTS=<WORKSPACE>,<WORKTREE_ROOT>
WORKTREE_ROOT=<WORKTREE_ROOT>
```

When a thread starts from a clean Git repository with a commit, 3PIN creates a `3pin/thread/<thread-id>` branch and a worktree at the configured root. The selected source folder stays pinned in the sidebar; the active worktree path and branch appear below it. The Changes tab compares the worktree with the commit the thread started from.

3PIN refuses worktree creation when the source repository has tracked or untracked changes. Repositories without Git or without a commit continue in the shared folder, with the reason shown in the sidebar. Deleting a thread removes its worktree only when it is clean; uncommitted changes block deletion and remain on disk. Clean deletion leaves the branch available in the source repository.

---

## Antigravity CLI Setup

3PIN registers **Antigravity CLI (`1.5.27`)** in [registry.py](backend/app/agents/registry.py) using `agy acp --process-per-session` (the command and arguments from the official ACP Registry `antigravity-acp` entry, verified with `agy acp --help`):

1. Verify Antigravity CLI is installed and signed in on your machine:
   ```bash
   agy --version
   agy acp --help
   ```
   *(Sign in from your own terminal with `agy acp --login` if you have not already; 3PIN never runs login/auth commands or stores credentials.)*
2. Add your sandbox folder to `ALLOWED_WORKSPACE_ROOTS` (or the first-run wizard) as usual.
3. **Permissions (Approvals):** Real captures show Antigravity sends ACP `session/request_permission` for shell commands (`kind="execute"`, `name="run_command"`) with one-time `allow_once` / `reject_once` options (`optionId` `allow` / `deny`). 3PIN maps these to **Approve** (`once`) / **Decline** (`reject`) cards and never offers "always allow". **Important:** Antigravity's default CLI mode auto-approves workspace file edits (`write_file`), so an edit can run without an approval card. Keep workspaces disposable and, if you want edit prompts, add `write_file(*)` to the `ask` list in your own `~/.gemini/antigravity-cli/settings.json` (3PIN does not modify Antigravity's global settings).
4. Streaming and command approvals are enabled from the real captures. Model selection and session resume stay disabled until a real Antigravity capture proves them. The **Setup** tab checks `agy --version` with a 15-second timeout and shows sign-in guidance only.

---

## Run traces and Runs page

Every agent run stores a persisted trace in SQLite (`runs` table) with timestamped events, elapsed durations, stop reason, outcome, token usage when the agent reports it (ACP `PromptResponse.usage`), and derived tool-call latencies. Click **Runs** in the sidebar to see recent runs, counts, average duration, tool-call summaries, a chronological timeline, and a **Download JSON** export. The protected API exposes `GET /runs`, `GET /runs/{run_id}`, and `GET /runs/{run_id}/export` (same optional bearer-token protection as other endpoints). Interrupted runs left active by a backend restart are marked `error` on startup.

---

## Evals

3PIN includes an offline eval harness in `evals/` for comparing agents on small coding tasks. Each task lives in `evals/tasks/<task-id>/` with `task.json` and a `template/` starting repo. Checks are harness-run only: `file_exists`, `file_contains`, and `command_exit_code` (executable from a small fixed allowlist, run with `shell=False` in the temp repo cwd and a timeout).

Run FakeAdapter (CI-safe, no external CLI) or a real agent manually:

```bash
uv run python -m evals.cli --list
uv run python -m evals.cli template-smoke --agent fake --allowed-root <WORKSPACE>
uv run python -m evals.cli template-smoke --agent opencode --allowed-root <WORKSPACE>
uv run python -m evals.cli template-smoke --compare
```

`--agent` accepts `fake`, `opencode`, or `antigravity`; `--allowed-root` is repeatable and defaults to `ALLOWED_WORKSPACE_ROOTS`; `--data-dir` overrides where `<data-dir>/evals/results/` JSON results are stored. Each eval run creates a disposable Git repository inside an allowed workspace root, copies the task template, commits it, runs the agent with that temp repo as its workspace, stores a result JSON, and removes only the temp repo it created in `finally`.

**Explicit eval permission mode:** real-agent evals pass an internal one-time `EvalPermissionPolicy` directly to a fresh `AcpAdapter`; it is never exposed through thread settings, environment variables, API, config, or UI. Each ACP permission request is evaluated independently: edit/write is approved once only when every target path resolves inside the temp repo (symlink escapes denied); execute is approved once only for an exact match in the task's `allowed_commands` list and only with no shell metacharacters (`;`, `&&`, `||`, `|`, `>`, `<`, newlines, backticks, `$(`); all other kinds are denied. It selects only `allow_once`/`reject_once`, never `allow_always`, and records each decision as a trace status event. Limitation: eval mode only governs requests the CLI actually sends; for example, Antigravity's default mode may auto-approve workspace edits, so do not treat eval mode as an OS sandbox. FakeAdapter tasks run in CI; real agents run only when you start them.

---

## Adding a New Adapter

### Option A: Add an ACP-Compatible CLI via the Registry (Recommended)
3PIN uses one generic [AcpAdapter](backend/app/agents/acp_adapter.py) built on the official `agent-client-protocol` Python SDK. Individual ACP agents require **zero** agent-specific branches in the adapter.

1. Confirm the CLI's exact ACP command and flags from official docs and by running `<cli> --help` locally.
2. Capture real sessions before registering the CLI with `scripts/capture_acp_session.py --command <exe> --arg=<flag>` (repeat `--arg` for each argument), covering text, read-only tools, and permission requests/approvals/denials. Anonymize with `uv run python scripts/anonymize_fixtures.py --write`, then replay the fixtures in tests; never fabricate protocol fields.
3. Add an `AcpAgentConfig` entry in `create_default_registry()` inside [registry.py](backend/app/agents/registry.py):
   ```python
   from backend.app.agents.acp_adapter import AcpAgentConfig
   from backend.app.agents.base import AgentCapabilities

   registry.register_acp(
       AcpAgentConfig(
           id="my-agent",
           display_name="My ACP Agent",
           command="my-agent-cli",  # resolved via shutil.which (handles .cmd on Windows)
           args=["--acp"],           # only verified flags from `<cli> --help`
           capabilities=AgentCapabilities(
               supports_streaming=True,
               supports_stop=True,
               supports_approvals=False,
               supports_model_selection=False,
               supports_resume=False,
           ),
       )
   )
   ```
4. Declare only capabilities proven by captures. The runner, API, and UI inspect `capabilities` and `GET /agents` rather than branching on agent IDs. Do not enable `supports_approvals` unless a real capture includes `session/request_permission`.

### Option B: Custom Non-ACP Subprocess Adapter
1. Subclass `AgentAdapter` in `backend/app/agents/` and implement `start(prompt, workspace, settings, *, thread_id, run_id)`, `stream_events()`, and `stop()` (always spawning subprocesses without `shell=True`).
2. Register the class via `registry.register(MyAdapter)` in `create_default_registry()`.

---

## Tests

Run the full test suite (unit + integration tests on temporary SQLite files; no Docker or external services needed):

```bash
uv run pytest -v
```

GitHub Actions runs the same suite on Ubuntu 24.04 for pushes to `main` and pull requests. Tests include a SQLite writer/poller concurrency test and an optional migration test that uses a fake source instead of a live MongoDB. Captured JSONL fixtures can be checked or anonymized with `python scripts/anonymize_fixtures.py` and `python scripts/anonymize_fixtures.py --write`.

Test coverage across the codebase:
- **Models, Repositories & Storage:** [test_models.py](backend/tests/test_models.py), [test_repositories.py](backend/tests/test_repositories.py), [test_migration.py](backend/tests/test_migration.py)
- **Run Traces & Evals:** [test_run_traces.py](backend/tests/test_run_traces.py), [test_evals.py](backend/tests/test_evals.py)
- **Health, Config & Auth:** [test_health.py](backend/tests/test_health.py), [test_auth.py](backend/tests/test_auth.py)
- **Adapters & Fixture Replays:** [test_fake_adapter.py](backend/tests/test_fake_adapter.py), [test_acp_adapter.py](backend/tests/test_acp_adapter.py) (replaying real OpenCode captures for text, read-only tools, edits, and `session/request_permission` approve/reject, real Antigravity CLI captures for text, read-only tools, and command permission approve/decline, plus `fake_acp_agent.py` subprocess tests for streaming, stop, crash, timeout, and sequential approvals)
- **Runner & Git Diff:** [test_runner.py](backend/tests/test_runner.py), [test_runner_integration.py](backend/tests/test_runner_integration.py), [test_git_service.py](backend/tests/test_git_service.py)
- **REST API & Streamlit UI:** [test_api.py](backend/tests/test_api.py), [test_api_integration.py](backend/tests/test_api_integration.py), [test_api_client.py](backend/tests/test_api_client.py), [test_ui_app.py](backend/tests/test_ui_app.py)
- **Launcher & First-run Config:** [test_launcher.py](backend/tests/test_launcher.py), [test_config_store.py](backend/tests/test_config_store.py)

---

## Future Upgrades

- **Approvals flow:** Interactive per-tool `Approve` (`once`) / `Decline` (`reject`) and captured edit previews are live for OpenCode, and command approvals are live for Antigravity CLI; future upgrades can consider session-scoped read-only allowlists, edit-approval guarantees for agents that auto-approve workspace edits, and `supports_approvals` across additional CLIs.
- **Docker per task:** Run each agent subprocess inside an ephemeral container with only the thread's workspace bind-mounted for stronger filesystem and network isolation.
- **Mini agent:** Add a small built-in Python agent loop for lightweight local tasks when no external CLI is needed.
- **More adapters:** Register Gemini CLI, Codex CLI, Claude Code, or other ACP-compliant CLIs once installed and inspected via `<cli> --help`.
- **OpenTelemetry (proposal only):** An opt-in OTLP exporter mapping run traces to spans is described in [docs/OPENTELEMETRY_PROPOSAL.md](docs/OPENTELEMETRY_PROPOSAL.md). No dependency or export code is added yet.
