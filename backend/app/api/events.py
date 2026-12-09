from fastapi import APIRouter, HTTPException, Query, Request, status

from backend.app.api.schemas import EventListResponse
from backend.app.db.repositories import ThreadRepository
from backend.app.services import AgentRunner

router = APIRouter(prefix="/threads", tags=["events"])


@router.get("/{thread_id}/events", response_model=EventListResponse)
async def get_thread_events(
    thread_id: str,
    request: Request,
    after: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
) -> EventListResponse:
    """Poll live agent events for a thread strictly after the `after` stream cursor."""
    thread_repo: ThreadRepository = request.app.state.thread_repo
    runner: AgentRunner = request.app.state.agent_runner

    thread = await thread_repo.get(thread_id)
    if thread is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Thread not found: {thread_id}",
        )

    events = await runner.list_events(thread_id, after=after, count=limit)
    last_id = events[-1].id if events else after
    return EventListResponse(thread_id=thread_id, events=events, last_id=last_id)
