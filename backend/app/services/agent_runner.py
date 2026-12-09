import asyncio
import contextlib
from dataclasses import dataclass
from uuid import uuid4

from redis.asyncio import Redis

from backend.app.agents.base import AgentAdapter
from backend.app.agents.registry import AgentRegistry
from backend.app.config import Settings
from backend.app.db.redis_client import append_stream_event, read_stream_events
from backend.app.db.repositories import MessageRepository, ThreadRepository
from backend.app.models import (
    AgentEvent,
    AgentEventType,
    Message,
    MessageRole,
    Thread,
    ThreadStatus,
)
from backend.app.services.workspace import validate_workspace


class ThreadNotFoundError(LookupError):
    """Raised when a thread ID does not exist."""


class ThreadAlreadyRunningError(RuntimeError):
    """Raised when starting a run on a thread that already has an active task."""


@dataclass
class _ActiveRun:
    """In-memory handle for a currently executing thread task."""

    run_id: str
    adapter: AgentAdapter
    task: asyncio.Task[None]
    stop_requested: bool = False


class AgentRunner:
    """Coordinates single-run-per-thread agent execution, Redis streaming, and persistence."""

    def __init__(
        self,
        *,
        thread_repo: ThreadRepository,
        message_repo: MessageRepository,
        redis_client: Redis,
        registry: AgentRegistry,
        settings: Settings,
        chunk_flush_interval: float = 0.15,
        chunk_flush_chars: int = 200,
    ) -> None:
        self._thread_repo = thread_repo
        self._message_repo = message_repo
        self._redis = redis_client
        self._registry = registry
        self._settings = settings
        self._chunk_flush_interval = chunk_flush_interval
        self._chunk_flush_chars = chunk_flush_chars
        self._active_runs: dict[str, _ActiveRun] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def is_running(self, thread_id: str) -> bool:
        """Return True if the thread currently has an active in-process run."""
        active = self._active_runs.get(thread_id)
        return active is not None and not active.task.done()

    async def start_run(self, thread_id: str, prompt: str) -> str:
        """Start an agent run as a background task and return its run_id."""
        lock = self._locks.setdefault(thread_id, asyncio.Lock())
        async with lock:
            thread = await self._thread_repo.get(thread_id)
            if thread is None:
                raise ThreadNotFoundError(f"Thread not found: {thread_id}")

            if self.is_running(thread_id) or thread.status == ThreadStatus.RUNNING:
                raise ThreadAlreadyRunningError(f"Thread {thread_id} already has a running task")

            self._registry.validate_name(thread.agent)
            workspace_path = validate_workspace(
                thread.workspace, self._settings.allowed_workspace_roots
            )

            run_id = uuid4().hex
            updated = await self._thread_repo.update(
                thread_id,
                status=ThreadStatus.RUNNING,
                active_run_id=run_id,
                last_error=None,
            )
            if updated is None:
                raise ThreadNotFoundError(f"Thread not found: {thread_id}")

            adapter = self._registry.create(thread.agent)
            active = _ActiveRun(
                run_id=run_id,
                adapter=adapter,
                task=asyncio.create_task(
                    self._execute_run_wrapper(updated, prompt, str(workspace_path), run_id, adapter)
                ),
            )
            # Re-bind the active object reference after task creation.
            self._active_runs[thread_id] = active
            return run_id

    async def _execute_run_wrapper(
        self,
        thread: Thread,
        prompt: str,
        workspace_path: str,
        run_id: str,
        adapter: AgentAdapter,
    ) -> None:
        """Wait a tick so _active_runs[thread.id] is populated, then execute the run."""
        await asyncio.sleep(0)
        active = self._active_runs.get(thread.id)
        if active is None or active.run_id != run_id:
            return
        await self._execute_run(thread, prompt, workspace_path, active)

    async def _push_event(self, event: AgentEvent) -> None:
        """Append an AgentEvent to the thread's Redis Stream."""
        await append_stream_event(self._redis, event)

    async def _stream_adapter_events(
        self,
        adapter: AgentAdapter,
        text_parts: list[str],
        error_messages: list[str],
        state: dict[str, object],
    ) -> None:
        """Consume adapter events, batch consecutive text/thought chunks, and push to Redis."""
        pending_template: AgentEvent | None = None
        pending_parts: list[str] = []
        pending_chars = 0

        async def _flush_pending() -> None:
            nonlocal pending_template, pending_parts, pending_chars
            if pending_template is None:
                return
            merged = pending_template.model_copy(update={"text": "".join(pending_parts)})
            pending_template = None
            pending_parts = []
            pending_chars = 0
            await self._push_event(merged)

        aiter = adapter.stream_events().__aiter__()
        next_task: asyncio.Task[AgentEvent] | None = None
        try:
            while True:
                if next_task is None:
                    next_task = asyncio.create_task(aiter.__anext__())

                try:
                    if pending_template is not None:
                        event = await asyncio.wait_for(
                            asyncio.shield(next_task),
                            timeout=self._chunk_flush_interval,
                        )
                    else:
                        event = await next_task
                    next_task = None
                except TimeoutError:
                    await _flush_pending()
                    continue
                except StopAsyncIteration:
                    next_task = None
                    break

                if event.type == AgentEventType.TEXT and event.text:
                    text_parts.append(event.text)

                if event.type in (AgentEventType.TEXT, AgentEventType.THOUGHT) and event.text:
                    if pending_template is not None and pending_template.type != event.type:
                        await _flush_pending()
                    if pending_template is None:
                        pending_template = event
                    pending_parts.append(event.text)
                    pending_chars += len(event.text)
                    if pending_chars >= self._chunk_flush_chars:
                        await _flush_pending()
                    continue

                await _flush_pending()
                if event.type == AgentEventType.ERROR or event.is_error:
                    state["saw_error"] = True
                    if event.text:
                        error_messages.append(event.text)
                if event.type == AgentEventType.DONE:
                    # Hold DONE until MongoDB persists the final message and thread status.
                    state["done_event"] = event
                    continue
                await self._push_event(event)
        finally:
            if next_task is not None and not next_task.done():
                next_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, StopAsyncIteration, Exception):
                    await next_task
            await _flush_pending()

    async def _execute_run(
        self,
        thread: Thread,
        prompt: str,
        workspace_path: str,
        active: _ActiveRun,
    ) -> None:
        """Run adapter lifecycle, stream events to Redis, and finalize MongoDB state."""
        text_parts: list[str] = []
        error_messages: list[str] = []
        state: dict[str, object] = {"saw_error": False, "done_event": None}
        timeout_budget = float(thread.settings.timeout_seconds) + 1.0

        try:
            if active.stop_requested:
                return
            await active.adapter.start(
                prompt,
                workspace_path,
                thread.settings,
                thread_id=thread.id,
                run_id=active.run_id,
            )
            if active.stop_requested:
                with contextlib.suppress(Exception):
                    await active.adapter.stop()
                return
            await asyncio.wait_for(
                self._stream_adapter_events(
                    active.adapter, text_parts, error_messages, state
                ),
                timeout=timeout_budget,
            )
        except TimeoutError:
            state["saw_error"] = True
            msg = f"Agent run timed out after {thread.settings.timeout_seconds}s"
            error_messages.append(msg)
            with contextlib.suppress(Exception):
                await active.adapter.stop()
            await self._push_event(
                AgentEvent(
                    thread_id=thread.id,
                    run_id=active.run_id,
                    type=AgentEventType.ERROR,
                    text=msg,
                    is_error=True,
                )
            )
            if state["done_event"] is None:
                state["done_event"] = AgentEvent(
                    thread_id=thread.id,
                    run_id=active.run_id,
                    type=AgentEventType.DONE,
                    is_error=True,
                    metadata={"stop_reason": "timeout"},
                )
        except asyncio.CancelledError:
            with contextlib.suppress(Exception):
                await active.adapter.stop()
            if not active.stop_requested:
                state["saw_error"] = True
                error_messages.append("Run task cancelled unexpectedly")
                await self._push_event(
                    AgentEvent(
                        thread_id=thread.id,
                        run_id=active.run_id,
                        type=AgentEventType.ERROR,
                        text="Run task cancelled unexpectedly",
                        is_error=True,
                    )
                )
        except Exception as exc:
            state["saw_error"] = True
            err_text = str(exc) or type(exc).__name__
            error_messages.append(err_text)
            with contextlib.suppress(Exception):
                await active.adapter.stop()
            await self._push_event(
                AgentEvent(
                    thread_id=thread.id,
                    run_id=active.run_id,
                    type=AgentEventType.ERROR,
                    text=err_text,
                    is_error=True,
                )
            )
        finally:
            done_event = state["done_event"]
            if active.stop_requested:
                final_status = ThreadStatus.STOPPED
                last_error: str | None = None
                await self._push_event(
                    AgentEvent(
                        thread_id=thread.id,
                        run_id=active.run_id,
                        type=AgentEventType.STATUS,
                        text="Run stopped",
                    )
                )
                final_done = (
                    done_event
                    if isinstance(done_event, AgentEvent)
                    else AgentEvent(
                        thread_id=thread.id,
                        run_id=active.run_id,
                        type=AgentEventType.DONE,
                        metadata={"stop_reason": "stopped"},
                    )
                )
            elif bool(state["saw_error"]):
                final_status = ThreadStatus.ERROR
                last_error = "; ".join(error_messages) if error_messages else "Agent run failed"
                final_done = (
                    done_event
                    if isinstance(done_event, AgentEvent)
                    else AgentEvent(
                        thread_id=thread.id,
                        run_id=active.run_id,
                        type=AgentEventType.DONE,
                        is_error=True,
                    )
                )
            else:
                final_status = ThreadStatus.IDLE
                last_error = None
                final_done = (
                    done_event
                    if isinstance(done_event, AgentEvent)
                    else AgentEvent(
                        thread_id=thread.id,
                        run_id=active.run_id,
                        type=AgentEventType.DONE,
                    )
                )

            assistant_text = "".join(text_parts)
            if assistant_text:
                await self._message_repo.append(
                    Message(
                        thread_id=thread.id,
                        role=MessageRole.ASSISTANT,
                        content=assistant_text,
                        agent=thread.agent,
                        run_id=active.run_id,
                    )
                )

            await self._thread_repo.update(
                thread.id,
                status=final_status,
                active_run_id=None,
                last_error=last_error,
            )

            # Emit DONE only after MongoDB has persisted the assistant message and final status.
            await self._push_event(final_done)

            if self._active_runs.get(thread.id) is active:
                self._active_runs.pop(thread.id, None)

    async def stop_run(self, thread_id: str) -> Thread:
        """Stop an active run cleanly and update thread status to stopped."""
        thread = await self._thread_repo.get(thread_id)
        if thread is None:
            raise ThreadNotFoundError(f"Thread not found: {thread_id}")

        active = self._active_runs.get(thread_id)
        if active is None:
            if thread.status == ThreadStatus.RUNNING:
                updated = await self._thread_repo.update(
                    thread_id, status=ThreadStatus.STOPPED, active_run_id=None
                )
                return updated or thread
            return thread

        active.stop_requested = True
        with contextlib.suppress(Exception):
            await active.adapter.stop()

        try:
            await asyncio.wait_for(asyncio.shield(active.task), timeout=5.0)
        except TimeoutError:
            active.task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await active.task

        updated = await self._thread_repo.get(thread_id)
        return updated or thread

    async def wait_for_run(self, thread_id: str, timeout: float = 10.0) -> None:
        """Await completion of the currently active task for a thread (helper for tests/shutdown)."""
        active = self._active_runs.get(thread_id)
        if active is not None:
            await asyncio.wait_for(active.task, timeout=timeout)

    async def list_events(
        self, thread_id: str, *, after: str | None = None, count: int = 200
    ) -> list[AgentEvent]:
        """Read live events for a thread after the given Redis Stream cursor."""
        return await read_stream_events(self._redis, thread_id, after=after, count=count)

    async def shutdown(self) -> None:
        """Stop all active runs cleanly during backend shutdown."""
        for thread_id in list(self._active_runs.keys()):
            with contextlib.suppress(Exception):
                await self.stop_run(thread_id)
