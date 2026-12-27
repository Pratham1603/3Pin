from fastapi import APIRouter, HTTPException, Request, status

from backend.app.api.schemas import GitDiffResponse
from backend.app.config import Settings
from backend.app.db.repositories import ThreadRepository
from backend.app.services import (
    GitUnavailableError,
    WorkspaceValidationError,
    get_git_diff,
)

router = APIRouter(prefix="/threads", tags=["diff"])


@router.get("/{thread_id}/diff", response_model=GitDiffResponse)
async def get_thread_diff(thread_id: str, request: Request) -> GitDiffResponse:
    """Return read-only git diff and untracked files for a thread's workspace."""
    thread_repo: ThreadRepository = request.app.state.thread_repo
    settings: Settings = request.app.state.settings

    thread = await thread_repo.get(thread_id)
    if thread is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Thread not found: {thread_id}",
        )

    try:
        result = await get_git_diff(
            thread.workspace,
            settings.allowed_workspace_roots,
            base_commit=thread.worktree_base_commit,
        )
    except WorkspaceValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except GitUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    return GitDiffResponse(
        is_git_repo=result.is_git_repo,
        diff=result.diff,
        untracked_files=result.untracked_files,
        untracked_previews=result.untracked_previews,
        untracked_skipped=result.untracked_skipped,
        truncated=result.truncated,
    )
