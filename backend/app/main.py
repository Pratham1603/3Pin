from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from backend.app.api.health import router as health_router
from backend.app.config import Settings, get_settings
from backend.app.db.mongo import create_mongo_client
from backend.app.db.redis_client import create_redis_client


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Manage startup and shutdown of MongoDB and Redis clients."""
    settings: Settings = getattr(app.state, "settings", None) or get_settings()
    app.state.settings = settings

    mongo_client = create_mongo_client(settings)
    redis_client = create_redis_client(settings)

    app.state.mongo_client = mongo_client
    app.state.mongo_db = mongo_client[settings.mongo_db]
    app.state.redis_client = redis_client

    try:
        yield
    finally:
        await redis_client.aclose()
        await mongo_client.close()


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application."""
    resolved_settings = settings or get_settings()
    app = FastAPI(title=resolved_settings.app_name, lifespan=lifespan)
    app.state.settings = resolved_settings
    app.include_router(health_router)
    return app


app = create_app()
