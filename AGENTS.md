# 3PIN contributor instructions

## Project

3PIN (AgentHub) is a local-first coding-agent control room. Keep the current architecture: Streamlit UI, FastAPI backend, Pydantic v2 models, local SQLite storage (standard-library `sqlite3` via `asyncio.to_thread`, WAL mode), and subprocess-based agent adapters using ACP where supported. Do not rebuild or replace these layers.

Main areas:

- `ui/`: Streamlit app, API client, and UI components.
- `backend/app/api/`: HTTP endpoints and authentication.
- `backend/app/services/`: agent runner, workspace validation, and read-only Git operations.
- `backend/app/agents/`: adapter interfaces, registry, ACP adapter, and fake agent.
- `backend/app/db/` and `backend/app/models/`: persistence and domain models.
- `backend/launcher.py`: one-command local launcher (`3pin` / `python -m backend`).
- `evals/`: offline eval harness, sample tasks, and internal one-time eval permission policy.
- `backend/tests/`: unit, integration, and captured ACP fixture tests.

## Run locally

1. Install dependencies with `uv sync`. No Docker, MongoDB, or Redis services are required.
2. Run the one-command launcher with `uv run 3pin` (or `uv run python -m backend`). It starts the backend and Streamlit on free `127.0.0.1` ports, writes rotating logs to `<data-dir>/logs/`, and opens the UI. On first run the UI wizard asks for allowed folders (no default; broad roots require confirmation) and saves them to `<data-dir>/config.json`, never the repo. Never point an agent at a personal or production repository for manual tests; use a disposable folder such as `<WORKSPACE>`. Optionally set `THREE_PIN_DATA_DIR` or pass `--data-dir` / `--port` / `--no-browser`.
3. Manual alternative: copy `.env.example` to `.env`, set `ALLOWED_WORKSPACE_ROOTS` to short, specific folders, then run `uv run uvicorn backend.app.main:app --host 127.0.0.1 --port 8000` in terminal 1 and `uv run streamlit run ui/app.py` in terminal 2 (`http://localhost:8501`). Otherwise the SQLite file lives under the local app data folder (`%APPDATA%\3PIN` on Windows).

## Tests

Run the full suite with `uv run pytest -v`. Tests use pytest and pytest-asyncio and storage uses temporary SQLite files, so no external services are needed. GitHub Actions runs the suite on Ubuntu 24.04 for pushes to `main` and pull requests. Captured fixture paths should be anonymized with `scripts/anonymize_fixtures.py` before committing. The optional MongoDB importer is `scripts/migrate_mongo_to_sqlite.py` and needs the `migration` extra (`uv sync --extra migration`); it never migrates Redis events.

## Safety rules

- Preserve allowed-workspace-root validation and keep backend binding on `127.0.0.1`.
- Spawn agents with the existing environment allowlist (`build_agent_env`). Do not pass unrelated secrets to subprocesses.
- OpenCode edit and bash permissions must remain `ask`, set with per-process environment overrides. Never modify global OpenCode configuration.
- Antigravity CLI runs with `agy acp --process-per-session`. Never add `--dangerously-skip-permissions`, modify `~/.gemini/antigravity-cli/settings.json`, or run its login/auth commands.
- Approval choices are one-time approve or reject. Never add an “always allow” path. Show the full command on approval cards.
- A user decline is a normal outcome matched by `tool_call_id`; it is not a run error.
- The eval permission policy stays internal to `evals/` (passed directly to a fresh `AcpAdapter` only by the eval harness, never exposed through settings, API, config, env, or UI). It selects only one-time `allow_once`/`reject_once` decisions and never adds an "always allow" path.
- Keep timeouts on subprocess and network operations. Keep Git operations read-only.
- Keep `/health` open. When API token authentication is enabled, protect other sensitive endpoints, including API docs and `/config`. The launcher must keep the backend and UI on `127.0.0.1`, pass the per-launch token only through child environment variables, and never write tokens to logs or source.
- Never store credentials or add secrets to source, logs, or fixtures. Do not run login, auth, update, or interactive agent commands.
- Never invent CLI flags, ACP messages, or fields. For real-agent behavior, consult the ACP specification and installed SDK source. Capture behavior with `scripts/capture_acp_session.py`; provide the exact PowerShell command and wait for the user to run it before implementing from the resulting fixture.

## Coding conventions

- Make small, focused changes that fit the existing module boundaries and public models.
- Prefer typed Pydantic models and the existing adapter/registry abstractions.
- Add or update focused tests for behavior changes and replay captured ACP fixtures instead of fabricating protocol data.
- Update `README.md` when user-visible behavior changes. Append short entries to `docs/LEARNINGS.md` and `docs/DECISIONS.md` for each completed phase.

## Phase and Git workflow

- Work only on the current numbered phase. Do not start the next phase until the user replies `approve`.
- Before each phase, read the relevant code and give a short plan covering files, models, endpoints, and tests. Ask about unclear requirements before coding.
- Make one small commit per numbered step, using `phase N step M: <short summary>`. Run `uv run pytest -v` and keep it green at every commit.
- Do not push after a commit. After the user approves a phase, run the full test suite, confirm `git status` is clean, show `git log --oneline -n 10`, and run plain `git push origin main`. Never force-push, rewrite history, or alter Git credentials/configuration. If the push fails, stop and show the exact error.
- End every phase with the requested report format and approval gate. Do not prepare or begin a later phase before approval.
