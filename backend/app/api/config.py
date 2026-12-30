import logging

from fastapi import APIRouter, HTTPException, Request, status

from backend.app.api.schemas import ConfigResponse, UpdateConfigRequest
from backend.app.config_store import (
    AppConfig,
    ConfigError,
    broad_root_warnings,
    normalize_workspace_roots,
    save_config,
)

router = APIRouter(tags=["config"])
logger = logging.getLogger(__name__)


def _response(request: Request) -> ConfigResponse:
    settings = request.app.state.settings
    roots = list(settings.allowed_workspace_roots)
    return ConfigResponse(
        configured=bool(roots),
        allowed_workspace_roots=roots,
        worktree_root=settings.worktree_root,
        broad_root_warnings=broad_root_warnings(roots),
    )


@router.get("/config", response_model=ConfigResponse)
async def get_local_config(request: Request) -> ConfigResponse:
    """Return current local setup state for the first-run wizard and UI."""
    return _response(request)


@router.put("/config", response_model=ConfigResponse)
async def update_local_config(
    payload: UpdateConfigRequest, request: Request
) -> ConfigResponse:
    """Validate and persist allowed folders in the data directory."""
    settings = request.app.state.settings
    try:
        roots = normalize_workspace_roots(payload.allowed_workspace_roots)
    except ConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc

    warnings = broad_root_warnings(roots)
    if warnings and not payload.confirm_broad_roots:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Selected folder(s) are broad: "
                + " ".join(warnings)
                + " Confirm that you want to use these broad folders to save them."
            ),
        )

    worktree_root = (
        payload.worktree_root.strip() if payload.worktree_root else None
    ) or None
    config = AppConfig(
        allowed_workspace_roots=roots,
        worktree_root=worktree_root,
    )
    try:
        save_config(settings.resolved_data_dir, config)
    except ConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)
        ) from exc

    settings.allowed_workspace_roots = roots
    settings.worktree_root = worktree_root
    if warnings:
        logger.warning(
            "Allowed workspace roots include broad or project-wide folder(s) (%s)",
            ", ".join(roots),
        )
    return _response(request)
