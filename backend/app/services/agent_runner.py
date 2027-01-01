import asyncio
import contextlib
from dataclasses import dataclass, field
from time import perf_counter
from typing import Literal
from uuid import uuid4


from backend.app.agents.acp_adapter import (
    PermissionAlreadyResolvedError,
    PermissionNotFoundError,
)
from backend.app.agents.base import AgentAdapter
from backend.app.agents.registry import AgentRegistry
from backend.app.config import Settings
from backend.app.db.sqlite import SQLiteEventStore
from backend.app.db.repositories import MessageRepository, RunRepository, ThreadRepository
from backend.app.models import (
    AgentEvent,
    AgentEventType,
    Message,
    MessageRole,
    PendingApproval,
    RunOutcome,
    RunRecord,
    RunTraceEvent,
    Thread,
    ThreadStatus,
    TokenUsage,
)
from backend.app.models.thread import utc_now
from backend.app.services.run_traces import derive_tool_calls
from backend.app.services.workspace import validate_workspace


class ThreadNotFoundError(LookupError):
    """Raised when a thread ID does not exist."""


class ThreadAlreadyRunningError(RuntimeError):
    """Raised when starting a run on a thread that already has an active task."""


class ApprovalNotFoundError(LookupError):
    """Raised when an approval request_id does not exist on the thread."""


class ApprovalAlreadyAnsweredError(RuntimeError):
    """Raised when an approval request_id was already answered or expired."""


@dataclass
class _ActiveRun:
    """In-memory handle for a currently executing thread task."""

    run_id: str
    adapter: AgentAdapter
    task: asyncio.Task[None]
    record: RunRecord
    started_monotonic: float = field(default_factory=perf_counter)
    trace_events: list[RunTraceEvent] = field(default_factory=list)
    trace_seq: int = 0
    stop_requested: bool = False
    pending_request_id: str | None = None


class AgentRunner:
    """Coordinates agent execution, SQLite event streaming, and persistence."""

    def __init__(
        self,
        *,
        thread_repo: ThreadRepository,
        message_repo: MessageRepository,
        event_store: SQLiteEventStore,
        run_repo: RunRepository,
        registry: AgentRegistry,
        settings: Settings,
        chunk_flush_interval: float = 0.15,
        chunk_flush_chars: int = 200,
    ) -> None:
        self._thread_repo = thread_repo
        self._message_repo = message_repo
        self._event_store = event_store
        self._run_repo = run_repo
        self._registry = registry
        self._settings = settings
        self._chunk_flush_interval = chunk_flush_interval
        self._chunk_flush_chars = chunk_flush_chars
        self._active_runs: dict[str, _ActiveRun] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._seen_request_ids: dict[str, set[str]] = {}
        self._answered_request_ids: dict[str, set[str]] = {}
        self._event_generations: dict[str, int] = {}
        self._event_waiters: dict[str, asyncio.Condition] = {}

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
                awaiting_approval=False,
                pending_approval=None,
                last_error=None,
            )
            if updated is None:
                raise ThreadNotFoundError(f"Thread not found: {thread_id}")

            record = RunRecord(
                run_id=run_id,
                thread_id=thread_id,
                agent=thread.agent,
                workspace=str(workspace_path),
                prompt=prompt,
                outcome=RunOutcome.RUNNING,
            )
            await self._run_repo.save(record)
            adapter = self._registry.create(thread.agent)
            active = _ActiveRun(
                run_id=run_id,
                adapter=adapter,
                task=asyncio.create_task(
                    self._execute_run_wrapper(updated, prompt, str(workspace_path), run_id, adapter)
                ),
                record=record,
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

    async def _push_event(
        self, event: AgentEvent, active: _ActiveRun | None = None
    ) -> None:
        """Append an AgentEvent to the thread event stream and active run trace."""
        if active is not None:
            active.trace_seq += 1
            active.trace_events.append(
                RunTraceEvent(
                    seq=active.trace_seq,
                    timestamp=utc_now(),
                    elapsed_ms=max(
                        0, int((perf_counter() - active.started_monotonic) * 1000)
                    ),
                    type=event.type,
                    text=event.text,
                    tool_name=event.tool_name,
                    tool_input=event.tool_input,
                    tool_output=event.tool_output,
                    is_error=event.is_error,
                    metadata=dict(event.metadata or {}),
                )
            )
        await self._event_store.append(event)
        self._event_generations[event.thread_id] = (
            self._event_generations.get(event.thread_id, 0) + 1
        )
        waiter = self._event_waiters.get(event.thread_id)
        if waiter is not None:
            async with waiter:
                waiter.notify_all()

    def event_generation(self, thread_id: str) -> int:
        """Return a monotonically increasing in-process event generation counter."""
        return self._event_generations.get(thread_id, 0)

    async def wait_for_event_change(
        self, thread_id: str, generation: int, *, timeout: float
    ) -> int:
        """Wait until the thread's event generation changes or timeout elapses."""
        waiter = self._event_waiters.get(thread_id)
        if waiter is None:
            waiter = asyncio.Condition()
            self._event_waiters[thread_id] = waiter
        async with waiter:
            if self._event_generations.get(thread_id, 0) == generation:
                try:
                    await asyncio.wait_for(waiter.wait(), timeout=timeout)
                except asyncio.TimeoutError:
                    pass
        return self._event_generations.get(thread_id, 0)

    async def _stream_adapter_events(
        self,
        thread_id: str,
        active: _ActiveRun,
        text_parts: list[str],
        error_messages: list[str],
        state: dict[str, object],
    ) -> None:
        """Consume adapter events, batch consecutive text/thought chunks, and persist them."""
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
            await self._push_event(merged, active)

        aiter = active.adapter.stream_events().__aiter__()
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

                if event.type == AgentEventType.PERMISSION_REQUEST:
                    raw_perm = (event.metadata or {}).get("permission")
                    if isinstance(raw_perm, dict):
                        pending = PendingApproval.model_validate(raw_perm)
                        active.pending_request_id = pending.request_id
                        self._seen_request_ids.setdefault(thread_id, set()).add(
                            pending.request_id
                        )
                        await self._thread_repo.update(
                            thread_id,
                            awaiting_approval=True,
                            pending_approval=pending,
                        )
                elif (event.metadata or {}).get("approval_timeout"):
                    timed_out_id = (event.metadata or {}).get("request_id")
                    clear_timeout = True
                    if isinstance(timed_out_id, str):
                        self._answered_request_ids.setdefault(thread_id, set()).add(
                            timed_out_id
                        )
                        if active.pending_request_id == timed_out_id:
                            active.pending_request_id = None
                        elif active.pending_request_id is not None:
                            clear_timeout = False
                    if clear_timeout:
                        await self._thread_repo.update(
                            thread_id,
                            awaiting_approval=False,
                            pending_approval=None,
                        )

                meta = event.metadata or {}
                if meta.get("denied"):
                    declined = state.setdefault("declined_tools", [])
                    if isinstance(declined, list):
                        declined.append(event.tool_name or event.text or "action")
                if event.type == AgentEventType.ERROR or (
                    event.is_error and not meta.get("denied")
                ):
                    state["saw_error"] = True
                    if event.text:
                        error_messages.append(event.text)
                if event.type == AgentEventType.DONE:
                    # Hold DONE until SQLite persists the final message and thread status.
                    state["done_event"] = event
                    continue
                await self._push_event(event, active)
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
        """Run adapter lifecycle, stream events to SQLite, and finalize thread state."""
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
                agent_session_id=thread.agent_session_id,
                thread_id=thread.id,
                run_id=active.run_id,
            )
            if active.stop_requested:
                with contextlib.suppress(Exception):
                    await active.adapter.stop()
                return
            await asyncio.wait_for(
                self._stream_adapter_events(
                    thread.id, active, text_parts, error_messages, state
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
                ),
                active,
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
                    ),
                    active,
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
                ),
                active,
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
                    ),
                    active,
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
            declined_tools = state.get("declined_tools") or []
            if (
                not assistant_text
                and isinstance(declined_tools, list)
                and declined_tools
                and not active.stop_requested
                and not bool(state["saw_error"])
            ):
                tools_summary = ", ".join(dict.fromkeys(str(t) for t in declined_tools))
                assistant_text = f"Declined by you ({tools_summary})."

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

            if active.adapter.agent_session_id is not None:
                await self._thread_repo.update(
                    thread.id,
                    agent_session_id=active.adapter.agent_session_id,
                )

            if active.pending_request_id is not None:
                self._answered_request_ids.setdefault(thread.id, set()).add(
                    active.pending_request_id
                )
                active.pending_request_id = None

            await self._thread_repo.update(
                thread.id,
                status=final_status,
                active_run_id=None,
                awaiting_approval=False,
                pending_approval=None,
                last_error=last_error,
            )

            # Emit DONE only after SQLite has persisted the assistant message and final status.
            await self._push_event(final_done, active)

            if final_status == ThreadStatus.STOPPED:
                outcome = RunOutcome.STOPPED
            elif final_status == ThreadStatus.ERROR:
                outcome = RunOutcome.ERROR
            else:
                outcome = RunOutcome.COMPLETED

            done_metadata = final_done.metadata or {}
            raw_stop_reason = done_metadata.get("stop_reason")
            stop_reason = (
                raw_stop_reason if isinstance(raw_stop_reason, str) else None
            )
            trace_events = list(active.trace_events)
            final_record = active.record.model_copy(
                update={
                    "completed_at": utc_now(),
                    "duration_ms": max(
                        0, int((perf_counter() - active.started_monotonic) * 1000)
                    ),
                    "outcome": outcome,
                    "stop_reason": stop_reason,
                    "error": last_error,
                    "token_usage": TokenUsage.from_mapping(
                        done_metadata.get("usage")
                    ),
                    "events": trace_events,
                    "tool_calls": derive_tool_calls(trace_events),
                }
            )
            await self._run_repo.save(final_record)

            if self._active_runs.get(thread.id) is active:
                self._active_runs.pop(thread.id, None)

    async def submit_approval(
        self,
        thread_id: str,
        request_id: str,
        decision: Literal["approve", "decline"],
    ) -> Thread:
        """Resolve a pending approval request for an active thread run."""
        lock = self._locks.setdefault(thread_id, asyncio.Lock())
        async with lock:
            thread = await self._thread_repo.get(thread_id)
            if thread is None:
                raise ThreadNotFoundError(f"Thread not found: {thread_id}")

            answered = self._answered_request_ids.setdefault(thread_id, set())
            if request_id in answered:
                raise ApprovalAlreadyAnsweredError(
                    f"Approval request already answered: {request_id}"
                )

            active = self._active_runs.get(thread_id)
            if active is None or active.pending_request_id != request_id:
                if request_id in self._seen_request_ids.get(thread_id, set()):
                    raise ApprovalAlreadyAnsweredError(
                        f"Approval request already answered: {request_id}"
                    )
                raise ApprovalNotFoundError(f"Unknown approval request: {request_id}")

            try:
                await active.adapter.resolve_permission(request_id, decision)
            except PermissionAlreadyResolvedError as exc:
                answered.add(request_id)
                active.pending_request_id = None
                raise ApprovalAlreadyAnsweredError(str(exc)) from exc
            except PermissionNotFoundError as exc:
                raise ApprovalNotFoundError(str(exc)) from exc

            answered.add(request_id)
            active.pending_request_id = None
            updated = await self._thread_repo.clear_pending_approval(
                thread_id, request_id
            )
            return updated or thread

    async def stop_run(self, thread_id: str) -> Thread:
        """Stop an active run cleanly and update thread status to stopped."""
        thread = await self._thread_repo.get(thread_id)
        if thread is None:
            raise ThreadNotFoundError(f"Thread not found: {thread_id}")

        active = self._active_runs.get(thread_id)
        if active is None:
            if thread.status == ThreadStatus.RUNNING or thread.awaiting_approval:
                updated = await self._thread_repo.update(
                    thread_id,
                    status=ThreadStatus.STOPPED,
                    active_run_id=None,
                    awaiting_approval=False,
                    pending_approval=None,
                )
                return updated or thread
            return thread

        active.stop_requested = True
        if active.pending_request_id is not None:
            self._answered_request_ids.setdefault(thread_id, set()).add(
                active.pending_request_id
            )
            active.pending_request_id = None
        await self._thread_repo.update(
            thread_id,
            awaiting_approval=False,
            pending_approval=None,
        )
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
        """Read live events for a thread after the given opaque SQLite cursor."""
        return await self._event_store.read(thread_id, after=after, count=count)

    async def shutdown(self) -> None:
        """Stop all active runs cleanly during backend shutdown."""
        for thread_id in list(self._active_runs.keys()):
            with contextlib.suppress(Exception):
                await self.stop_run(thread_id)
