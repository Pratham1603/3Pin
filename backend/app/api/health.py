from typing import Literal

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from backend.app.db.mongo import ping_mongo
from backend.app.db.redis_client import ping_redis

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    """Health check response summarizing backend dependencies."""

    status: Literal["ok", "degraded"]
    mongo: Literal["ok", "error"]
    redis: Literal["ok", "error"]


@router.get("/health", response_model=HealthResponse)
async def health_check(request: Request) -> JSONResponse:
    """Check connectivity to MongoDB and Redis."""
    mongo_ok = await ping_mongo(request.app.state.mongo_client)
    redis_ok = await ping_redis(request.app.state.redis_client)

    is_healthy = mongo_ok and redis_ok
    payload = HealthResponse(
        status="ok" if is_healthy else "degraded",
        mongo="ok" if mongo_ok else "error",
        redis="ok" if redis_ok else "error",
    )
    http_status = status.HTTP_200_OK if is_healthy else status.HTTP_503_SERVICE_UNAVAILABLE
    return JSONResponse(status_code=http_status, content=payload.model_dump())
