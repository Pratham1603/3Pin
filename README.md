# AgentHub

A local-first web UI and FastAPI backend that controls multiple coding-agent CLIs from one interface.

## Prerequisites

- Python 3.11+
- [`uv`](https://docs.astral.sh/uv/)
- Docker & Docker Compose (for MongoDB and Redis)

## Setup (Phase 0)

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
4. Start the FastAPI backend:
   ```bash
   uv run uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --reload
   ```
5. Check health:
   ```bash
   curl http://127.0.0.1:8000/health
   ```
6. Run tests:
   ```bash
   uv run pytest
   ```
