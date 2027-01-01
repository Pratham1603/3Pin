from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import TYPE_CHECKING

from backend.app.models import AgentEvent

if TYPE_CHECKING:
    from backend.app.services.agent_runner import AgentRunner


def format_sse_event(event: AgentEvent) -> str:
    """Serialize one AgentEvent as a Server-Sent Events frame."""
    lines: list[str] = []
    if event.id:
        lines.append(f"id: {event.id}")
    lines.append("event: agent")
    lines.append(f"data: {event.model_dump_json()}")
    return "\n".join(lines) + "\n\n"


async def iter_thread_event_stream(
    runner: AgentRunner,
    thread_id: str,
    *,
    after: str | None,
    heartbeat_seconds: float = 15.0,
    batch_size: int = 200,
    is_disconnected: Callable[[], Awaitable[bool]] | None = None,
) -> AsyncIterator[str]:
    """Yield SSE frames strictly after `after`, using durable events plus notifications."""
    cursor = after
    generation = runner.event_generation(thread_id)

    async def disconnected() -> bool:
        return await is_disconnected() if is_disconnected is not None else False

    while True:
        events = await runner.list_events(thread_id, after=cursor, count=batch_size)
        if events:
            for event in events:
                if await disconnected():
                    return
                yield format_sse_event(event)
                if event.id:
                    cursor = event.id
            generation = runner.event_generation(thread_id)
            continue

        if await disconnected():
            return
        next_generation = await runner.wait_for_event_change(
            thread_id, generation, timeout=heartbeat_seconds
        )
        if next_generation == generation:
            if await disconnected():
                return
            yield ": ping\n\n"
        else:
            generation = next_generation
