from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Request, Response, status

from backend.app.agents import AgentRegistry, UnknownAgentError
from backend.app.api.schemas import (
    ApprovalDecisionRequest,
    CreateMessageRequest,
    CreateThreadRequest,
    ModelOption,
    RunStartedResponse,
    ThreadDetailResponse,
    UpdateThreadRequest,
)
from backend.app.config import Settings
from backend.app.db.redis_client import thread_stream_key
from backend.app.db.repositories import MessageRepository, ThreadRepository
from backend.app.models import Message, MessageRole, Thread, ThreadStatus
from backend.app.services import (
    AgentRunner,
    ApprovalAlreadyAnsweredError,
    ApprovalNotFoundError,
    DirtySourceRepositoryError,
    DirtyWorktreeError,
    ThreadAlreadyRunningError,
    ThreadNotFoundError,
    WorkspaceValidationError,
    WorktreeOperationError,
    prepare_thread_workspace,
    remove_thread_worktree,
    validate_workspace,
)

router = APIRouter(prefix="/threads", tags=["threads"])


def _validate_agent_and_workspace(
    *,
    agent: str | None,
    workspace: str | None,
    registry: AgentRegistry,
    settings: Settings,
) -> None:
    """Validate agent name and workspace path, raising HTTP 422 on invalid input."""
    try:
        if agent is not None:
            registry.validate_name(agent)
        if workspace is not None:
            validate_workspace(workspace, settings.allowed_workspace_roots)
    except (UnknownAgentError, WorkspaceValidationError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc


@router.post("", response_model=Thread, status_code=status.HTTP_201_CREATED)
async def create_thread(payload: CreateThreadRequest, request: Request) -> Thread:
    """Create a new thread after validating agent name and workspace path."""
    registry: AgentRegistry = request.app.state.agent_registry
    settings: Settings = request.app.state.settings
    thread_repo: ThreadRepository = request.app.state.thread_repo

    _validate_agent_and_workspace(
        agent=payload.agent,
        workspace=payload.workspace,
        registry=registry,
        settings=settings,
    )

    thread_id = uuid4().hex
    try:
        binding = await prepare_thread_workspace(
            payload.workspace,
            thread_id,
            settings.allowed_workspace_roots,
            settings.worktree_root,
        )
    except WorkspaceValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    except DirtySourceRepositoryError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    except WorktreeOperationError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc

    thread = Thread(
        id=thread_id,
        title=payload.title,
        agent=payload.agent,
        workspace=str(binding.workspace),
        source_workspace=str(binding.source_workspace),
        workspace_mode=binding.mode,
        workspace_notice=binding.notice,
        worktree_path=str(binding.worktree_path) if binding.worktree_path else None,
        worktree_repo=str(binding.worktree_repo) if binding.worktree_repo else None,
        worktree_branch=binding.branch,
        worktree_base_commit=binding.base_commit,
        settings=payload.settings,
    )
    try:
        return await thread_repo.create(thread)
    except Exception:
        if binding.worktree_path and binding.worktree_repo:
            try:
                await remove_thread_worktree(
                    str(binding.worktree_path), str(binding.worktree_repo)
                )
            except WorktreeOperationError:
                pass
        raise


@router.get("", response_model=list[Thread])
async def list_threads(
    request: Request,
    limit: int = Query(default=100, ge=1, le=500),
) -> list[Thread]:
    """List threads ordered by most recently updated first."""
    thread_repo: ThreadRepository = request.app.state.thread_repo
    return await thread_repo.list(limit=limit)


@router.get("/{thread_id}", response_model=ThreadDetailResponse)
async def get_thread(thread_id: str, request: Request) -> ThreadDetailResponse:
    """Return a thread with its persisted message history."""
    thread_repo: ThreadRepository = request.app.state.thread_repo
    message_repo: MessageRepository = request.app.state.message_repo

    thread = await thread_repo.get(thread_id)
    if thread is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Thread not found: {thread_id}",
        )
    messages = await message_repo.list_by_thread(thread_id)
    return ThreadDetailResponse(**thread.model_dump(), messages=messages)


@router.get("/{thread_id}/model-options", response_model=list[ModelOption])
async def get_thread_model_options(
    thread_id: str, request: Request
) -> list[ModelOption]:
    """Load model choices from the selected agent for an idle thread."""
    thread_repo: ThreadRepository = request.app.state.thread_repo
    runner: AgentRunner = request.app.state.agent_runner
    registry: AgentRegistry = request.app.state.agent_registry
    settings: Settings = request.app.state.settings
    thread = await thread_repo.get(thread_id)
    if thread is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Thread not found: {thread_id}",
        )
    if runner.is_running(thread_id) or thread.status == ThreadStatus.RUNNING:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Thread {thread_id} is currently running",
        )

    agent_info = registry.get(thread.agent)
    if not agent_info.capabilities.supports_model_selection:
        return []
    try:
        workspace = validate_workspace(thread.workspace, settings.allowed_workspace_roots)
        adapter = registry.create(thread.agent)
        return [
            ModelOption.model_validate(option)
            for option in await adapter.get_model_options(str(workspace))
        ]
    except WorkspaceValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Could not load model options for {thread.agent}.",
        ) from exc


@router.patch("/{thread_id}", response_model=Thread)
async def update_thread(
    thread_id: str, payload: UpdateThreadRequest, request: Request
) -> Thread:
    """Update thread metadata or settings unless a run is currently active."""
    registry: AgentRegistry = request.app.state.agent_registry
    settings: Settings = request.app.state.settings
    thread_repo: ThreadRepository = request.app.state.thread_repo
    runner: AgentRunner = request.app.state.agent_runner

    thread = await thread_repo.get(thread_id)
    if thread is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Thread not found: {thread_id}",
        )

    if runner.is_running(thread_id) or thread.status == ThreadStatus.RUNNING:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Thread {thread_id} is currently running and cannot be modified",
        )

    _validate_agent_and_workspace(
        agent=payload.agent,
        workspace=payload.workspace,
        registry=registry,
        settings=settings,
    )

    if (
        thread.workspace_mode == "worktree"
        and payload.workspace is not None
        and validate_workspace(payload.workspace, settings.allowed_workspace_roots)
        != Path(thread.source_workspace or thread.workspace).expanduser().resolve()
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This thread is pinned to its managed worktree. Create a new thread to change project folders.",
        )

    update_values = {
        "title": payload.title,
        "agent": payload.agent,
        "settings": payload.settings,
    }
    if thread.workspace_mode != "worktree":
        update_values["workspace"] = payload.workspace
        if payload.workspace is not None:
            update_values["source_workspace"] = str(
                validate_workspace(payload.workspace, settings.allowed_workspace_roots)
            )
    updated = await thread_repo.update(thread_id, **update_values)
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Thread not found: {thread_id}",
        )
    return updated


@router.delete("/{thread_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_thread(thread_id: str, request: Request) -> Response:
    """Delete an idle thread, its messages, and its live-event stream."""
    thread_repo: ThreadRepository = request.app.state.thread_repo
    message_repo: MessageRepository = request.app.state.message_repo
    runner: AgentRunner = request.app.state.agent_runner
    thread = await thread_repo.get(thread_id)
    if thread is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Thread not found: {thread_id}",
        )
    if runner.is_running(thread_id) or thread.status == ThreadStatus.RUNNING:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Thread {thread_id} is currently running and cannot be deleted",
        )

    if thread.worktree_path and thread.worktree_repo:
        try:
            await remove_thread_worktree(thread.worktree_path, thread.worktree_repo)
        except DirtyWorktreeError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail=str(exc)
            ) from exc
        except WorktreeOperationError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail=str(exc)
            ) from exc

    redis_client = request.app.state.redis_client
    await redis_client.delete(thread_stream_key(thread_id))
    await message_repo.delete_by_thread(thread_id)
    if not await thread_repo.delete(thread_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Thread not found: {thread_id}",
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _derive_thread_title(prompt: str, max_length: int = 40) -> str:
    """Derive a concise thread title from the first user prompt."""
    collapsed = " ".join(prompt.split()).strip()
    if not collapsed:
        return "New thread"
    if len(collapsed) <= max_length:
        return collapsed
    return collapsed[: max_length - 3].rstrip() + "..."


@router.post(
    "/{thread_id}/messages",
    response_model=RunStartedResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def post_message(
    thread_id: str, payload: CreateMessageRequest, request: Request
) -> RunStartedResponse:
    """Save a user message and start an asynchronous agent run for the thread."""
    registry: AgentRegistry = request.app.state.agent_registry
    settings: Settings = request.app.state.settings
    thread_repo: ThreadRepository = request.app.state.thread_repo
    message_repo: MessageRepository = request.app.state.message_repo
    runner: AgentRunner = request.app.state.agent_runner

    thread = await thread_repo.get(thread_id)
    if thread is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Thread not found: {thread_id}",
        )

    if runner.is_running(thread_id) or thread.status == ThreadStatus.RUNNING:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Thread {thread_id} already has a running task",
        )

    _validate_agent_and_workspace(
        agent=thread.agent,
        workspace=thread.workspace,
        registry=registry,
        settings=settings,
    )

    if thread.title == "New thread":
        derived_title = _derive_thread_title(payload.content)
        if derived_title != "New thread":
            await thread_repo.update(thread_id, title=derived_title)

    user_message = await message_repo.append(
        Message(
            thread_id=thread_id,
            role=MessageRole.USER,
            content=payload.content,
            agent=thread.agent,
        )
    )

    try:
        run_id = await runner.start_run(thread_id, payload.content)
    except ThreadNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ThreadAlreadyRunningError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except (UnknownAgentError, WorkspaceValidationError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc

    return RunStartedResponse(thread_id=thread_id, run_id=run_id, message=user_message)


@router.post("/{thread_id}/stop", response_model=Thread)
async def stop_thread_run(thread_id: str, request: Request) -> Thread:
    """Stop an active run on the thread cleanly."""
    runner: AgentRunner = request.app.state.agent_runner
    try:
        return await runner.stop_run(thread_id)
    except ThreadNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/{thread_id}/new-conversation", response_model=Thread)
async def start_new_conversation(thread_id: str, request: Request) -> Thread:
    """Clear a thread's agent session so its next message starts fresh context."""
    thread_repo: ThreadRepository = request.app.state.thread_repo
    runner: AgentRunner = request.app.state.agent_runner
    thread = await thread_repo.get(thread_id)
    if thread is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Thread not found: {thread_id}",
        )
    if runner.is_running(thread_id) or thread.status == ThreadStatus.RUNNING:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Thread {thread_id} is currently running and cannot start a new conversation",
        )
    updated = await thread_repo.update(thread_id, agent_session_id=None)
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Thread not found: {thread_id}",
        )
    return updated


@router.post("/{thread_id}/approvals", response_model=Thread)
async def submit_thread_approval(
    thread_id: str, payload: ApprovalDecisionRequest, request: Request
) -> Thread:
    """Approve or decline a pending permission request for the active thread run."""
    runner: AgentRunner = request.app.state.agent_runner
    try:
        return await runner.submit_approval(
            thread_id, payload.request_id, payload.decision
        )
    except (ThreadNotFoundError, ApprovalNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ApprovalAlreadyAnsweredError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
