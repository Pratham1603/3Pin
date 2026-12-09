# AgentHub

A local-first web UI and FastAPI backend that controls multiple coding-agent CLIs from one interface using the **Agent Client Protocol (ACP)**.

> **Safety Warning:** Coding agents can read, edit files, and run shell commands inside the thread's project folder.
> - OpenCode is launched with per-process `OPENCODE_PERMISSION={"edit":"ask","bash":"ask"}` (without modifying your global OpenCode config), so file edits and shell commands require an explicit **Approve** (`once`) or **Decline** (`reject`) click in the UI (never "always allow", and unanswered requests time out and decline after 120 seconds).
> - Even with approvals enabled, always use **throwaway or version-controlled repos** and keep `ALLOWED_WORKSPACE_ROOTS` in `.env` as short and specific as possible (for example, `C:\Users\Pratham\agenthub-sandbox`).

## Prerequisites

- Python 3.11+
- [`uv`](https://docs.astral.sh/uv/)
- Docker & Docker Compose (for MongoDB and Redis)
- Node.js / `npx` (optional, if running npm-distributed ACP agents)

## Setup

1. Copy `.env.example` to `.env` and adjust settings if needed:
   ```bash
   cp .env.example .env
   ```
2. Install Python dependencies:
   ```bash
   uv sync
   ```
3. Start MongoDB and Redis (bound to `127.0.0.1`):
   ```bash
   docker compose up -d
   ```

## Run the App

1. **Terminal 1 — Start the FastAPI backend** (bound to `127.0.0.1:8000`):
   ```bash
   uv run uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
   ```
   Verify health:
   ```bash
   curl http://127.0.0.1:8000/health
   ```

2. **Terminal 2 — Start the Streamlit UI**:
   ```bash
   uv run streamlit run ui/app.py
   ```
   Open [http://localhost:8501](http://localhost:8501) in your browser.

3. **Run tests**:
   ```bash
   uv run pytest -v
   ```

## Add OpenCode

AgentHub registers **OpenCode (`1.19.6`)** in [registry.py](backend/app/agents/registry.py) using `opencode acp`:

1. Verify OpenCode is installed and signed in on your machine:
   ```bash
   opencode --version
   opencode acp --help
   ```
   *(Sign in from your own terminal with `opencode auth login` if you have not already.)*
2. Add your sandbox folder to `ALLOWED_WORKSPACE_ROOTS` in `.env` (for example, `ALLOWED_WORKSPACE_ROOTS=.,C:\Users\Pratham\agenthub-sandbox`).
3. **Permissions (Approvals):** AgentHub configures OpenCode per-process with `OPENCODE_PERMISSION={"edit":"ask","bash":"ask"}` in [registry.py](backend/app/agents/registry.py), leaving your global OpenCode config untouched. Every `edit` or `bash` call prompts an interactive **Approve** (`once`) / **Decline** (`reject`) card in the Chat tab (with a 120-second default timeout that auto-declines).

## Adding a New ACP Agent via the Registry

AgentHub uses one generic [AcpAdapter](backend/app/agents/acp_adapter.py) built on the official `agent-client-protocol` Python SDK. Individual agents require **zero** agent-specific branches in the adapter—each agent is just an `AcpAgentConfig` entry registered in [registry.py](backend/app/agents/registry.py).

1. Confirm the CLI's exact ACP command and flags by running `<cli> --help` locally.
2. Add an `AcpAgentConfig` entry in `create_default_registry()` inside `backend/app/agents/registry.py`:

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

3. Declare only the capabilities the agent actually supports (`supports_streaming`, `supports_stop`, etc.). The rest of the application reads `capabilities` and `registry.list_agents()` rather than branching on agent IDs.
