from fastapi import APIRouter, Header, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse

from backend.app.api.schemas import EventListResponse
from backend.app.db.repositories import ThreadRepository
from backend.app.services import AgentRunner
from backend.app.services.event_stream import iter_thread_event_stream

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


def resolve_stream_cursor(
    after: str | None, last_event_id: str | None
) -> str | None:
    """Resolve SSE resume cursor, preferring the Last-Event-ID header."""
    if last_event_id is not None and last_event_id.strip():
        return last_event_id.strip()
    return after


@router.get(
    "/{thread_id}/events/stream",
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "Server-Sent Events stream using the same opaque cursor IDs.",
            "content": {"text/event-stream": {}},
        }
    },
)
async def stream_thread_events(
    thread_id: str,
    request: Request,
    after: str | None = Query(default=None),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
) -> StreamingResponse:
    """Stream thread events with SSE using Last-Event-ID or the `after` cursor."""
    thread_repo: ThreadRepository = request.app.state.thread_repo
    runner: AgentRunner = request.app.state.agent_runner

    thread = await thread_repo.get(thread_id)
    if thread is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Thread not found: {thread_id}",
        )

    cursor = resolve_stream_cursor(after, last_event_id)
    heartbeat = request.app.state.settings.sse_heartbeat_seconds
    return StreamingResponse(
        iter_thread_event_stream(
            runner,
            thread_id,
            after=cursor,
            heartbeat_seconds=heartbeat,
            is_disconnected=request.is_disconnected,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
