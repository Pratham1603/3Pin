from typing import Literal

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    """Health check response for the local SQLite store."""

    status: Literal["ok", "degraded"]
    storage: Literal["ok", "error"]
    storage_backend: Literal["sqlite"] = "sqlite"


@router.get("/health", response_model=HealthResponse)
async def health_check(request: Request) -> JSONResponse:
    storage_ok = await request.app.state.storage.ping()
    payload = HealthResponse(
        status="ok" if storage_ok else "degraded",
        storage="ok" if storage_ok else "error",
    )
    http_status = status.HTTP_200_OK if storage_ok else status.HTTP_503_SERVICE_UNAVAILABLE
    return JSONResponse(status_code=http_status, content=payload.model_dump())
