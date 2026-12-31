from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import logging
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from backend.app.agents import AgentRegistry, create_default_registry
from backend.app.api.agents import router as agents_router
from backend.app.api.auth import require_api_token
from backend.app.api.config import router as config_router
from backend.app.api.diff import router as diff_router
from backend.app.api.events import router as events_router
from backend.app.api.health import router as health_router
from backend.app.api.runs import router as runs_router
from backend.app.api.threads import router as threads_router
from backend.app.config import Settings, get_settings
from backend.app.config_store import find_broad_workspace_roots
from backend.app.db.repositories import MessageRepository, RunRepository, ThreadRepository
from backend.app.db.sqlite import SQLiteDatabase, SQLiteEventStore
from backend.app.services import AgentRunner

logger = logging.getLogger(__name__)


def _warn_if_workspace_roots_include_project(settings: Settings) -> None:
    """Warn when configured agent roots are broad or include the 3PIN project."""
    broad_roots = find_broad_workspace_roots(settings.allowed_workspace_roots)
    if broad_roots:
        logger.warning(
            "ALLOWED_WORKSPACE_ROOTS includes broad or project-wide folder(s) (%s)",
            ", ".join(map(str, broad_roots)),
        )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Initialize and close the local SQLite store and runner."""
    settings: Settings = app.state.settings
    _warn_if_workspace_roots_include_project(settings)
    registry: AgentRegistry = getattr(app.state, "agent_registry", None) or create_default_registry()
    app.state.agent_registry = registry
    owns_database = not hasattr(app.state, "database")
    if owns_database:
        app.state.database = SQLiteDatabase(settings.sqlite_path)
    database: SQLiteDatabase = app.state.database
    await database.initialize()
    app.state.storage = database
    if not hasattr(app.state, "thread_repo"):
        app.state.thread_repo = ThreadRepository(database)
    if not hasattr(app.state, "message_repo"):
        app.state.message_repo = MessageRepository(database)
    if not hasattr(app.state, "event_store"):
        app.state.event_store = SQLiteEventStore(database)
    if not hasattr(app.state, "run_repo"):
        app.state.run_repo = RunRepository(database)
    if not hasattr(app.state, "agent_runner"):
        app.state.agent_runner = AgentRunner(
            thread_repo=app.state.thread_repo,
            message_repo=app.state.message_repo,
            event_store=app.state.event_store,
            run_repo=app.state.run_repo,
            registry=registry,
            settings=settings,
        )
    for thread_id in await app.state.thread_repo.recover_interrupted_runs():
        logger.warning("Marked interrupted thread %s as stopped after backend restart", thread_id)
    for run_id in await app.state.run_repo.recover_interrupted_runs():
        logger.warning("Marked interrupted run %s as error after backend restart", run_id)
    try:
        yield
    finally:
        await app.state.agent_runner.shutdown()
        if owns_database:
            await database.close()


def create_app(
    settings: Settings | None = None,
    *,
    registry: AgentRegistry | None = None,
    database: SQLiteDatabase | None = None,
) -> FastAPI:
    """Create and configure the SQLite-backed FastAPI application."""
    resolved_settings = settings or get_settings()
    app = FastAPI(title=resolved_settings.app_name, lifespan=lifespan)
    app.state.settings = resolved_settings

    @app.middleware("http")
    async def protect_api_docs(request: Request, call_next):
        if request.url.path in {"/docs", "/redoc", "/openapi.json"}:
            try:
                await require_api_token(request)
            except HTTPException as exc:
                return JSONResponse(
                    status_code=exc.status_code,
                    content={"detail": exc.detail},
                    headers=exc.headers,
                )
        return await call_next(request)

    if registry is not None:
        app.state.agent_registry = registry
    if database is not None:
        app.state.database = database
    app.include_router(health_router)
    auth_deps = [Depends(require_api_token)]
    app.include_router(agents_router, dependencies=auth_deps)
    app.include_router(config_router, dependencies=auth_deps)
    app.include_router(threads_router, dependencies=auth_deps)
    app.include_router(events_router, dependencies=auth_deps)
    app.include_router(diff_router, dependencies=auth_deps)
    app.include_router(runs_router, dependencies=auth_deps)
    return app


app = create_app()
