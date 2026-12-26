from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
import logging
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from backend.app.agents import AgentRegistry, create_default_registry
from backend.app.api.agents import router as agents_router
from backend.app.api.auth import require_api_token
from backend.app.api.diff import router as diff_router
from backend.app.api.events import router as events_router
from backend.app.api.health import router as health_router
from backend.app.api.threads import router as threads_router
from backend.app.config import Settings, get_settings
from backend.app.db.mongo import create_mongo_client
from backend.app.db.redis_client import create_redis_client
from backend.app.db.repositories import MessageRepository, ThreadRepository, ensure_indexes
from backend.app.services import AgentRunner

logger = logging.getLogger(__name__)


def _warn_if_workspace_roots_include_project(settings: Settings) -> None:
    """Warn when configured agent roots include the 3PIN source directory."""
    project_root = Path(__file__).resolve().parents[2]
    includes_project_root = False
    for root in settings.allowed_workspace_roots:
        if root.strip() == "." or Path(root).expanduser().resolve() == project_root:
            includes_project_root = True
            break
    if includes_project_root:
        logger.warning(
            "ALLOWED_WORKSPACE_ROOTS includes the 3PIN project folder (%s); "
            "agents can access project files. Use a dedicated sandbox for agent runs.",
            project_root,
        )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Manage startup and shutdown of MongoDB, Redis, repositories, and AgentRunner."""
    settings: Settings = getattr(app.state, "settings", None) or get_settings()
    app.state.settings = settings
    _warn_if_workspace_roots_include_project(settings)

    registry: AgentRegistry = getattr(app.state, "agent_registry", None) or create_default_registry()
    app.state.agent_registry = registry

    owns_mongo = not hasattr(app.state, "mongo_db")
    owns_redis = not hasattr(app.state, "redis_client")

    mongo_client: Any = getattr(app.state, "mongo_client", None)
    if owns_mongo:
        mongo_client = create_mongo_client(settings)
        app.state.mongo_client = mongo_client
        app.state.mongo_db = mongo_client[settings.mongo_db]
        with suppress(Exception):
            await ensure_indexes(app.state.mongo_db)

    redis_client: Any = getattr(app.state, "redis_client", None)
    if owns_redis:
        redis_client = create_redis_client(settings)
        app.state.redis_client = redis_client

    if not hasattr(app.state, "thread_repo"):
        app.state.thread_repo = ThreadRepository(app.state.mongo_db)
    if not hasattr(app.state, "message_repo"):
        app.state.message_repo = MessageRepository(app.state.mongo_db)
    if not hasattr(app.state, "agent_runner"):
        app.state.agent_runner = AgentRunner(
            thread_repo=app.state.thread_repo,
            message_repo=app.state.message_repo,
            redis_client=app.state.redis_client,
            registry=registry,
            settings=settings,
        )

    recovered_thread_ids = await app.state.thread_repo.recover_interrupted_runs()
    for thread_id in recovered_thread_ids:
        logger.warning(
            "Marked interrupted thread %s as stopped after backend restart", thread_id
        )

    try:
        yield
    finally:
        await app.state.agent_runner.shutdown()
        if owns_redis and redis_client is not None:
            await redis_client.aclose()
        if owns_mongo and mongo_client is not None:
            await mongo_client.close()


def create_app(
    settings: Settings | None = None,
    *,
    registry: AgentRegistry | None = None,
    mongo_db: Any = None,
    redis_client: Any = None,
) -> FastAPI:
    """Create and configure the FastAPI application."""
    resolved_settings = settings or get_settings()
    app = FastAPI(title=resolved_settings.app_name, lifespan=lifespan)
    app.state.settings = resolved_settings

    @app.middleware("http")
    async def protect_api_docs(request: Request, call_next: Any) -> Any:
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
    if mongo_db is not None:
        app.state.mongo_db = mongo_db
    if redis_client is not None:
        app.state.redis_client = redis_client

    auth_deps = [Depends(require_api_token)]
    app.include_router(health_router)
    app.include_router(agents_router, dependencies=auth_deps)
    app.include_router(threads_router, dependencies=auth_deps)
    app.include_router(events_router, dependencies=auth_deps)
    app.include_router(diff_router, dependencies=auth_deps)
    return app


app = create_app()
