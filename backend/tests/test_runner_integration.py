import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import pytest

from backend.app.agents import AgentAdapter, AgentCapabilities, AgentRegistry, FakeAdapter
from backend.app.config import Settings
from backend.app.db.repositories import MessageRepository, RunRepository, ThreadRepository
from backend.app.db.sqlite import SQLiteDatabase, SQLiteEventStore
from backend.app.models import (
    AgentEvent,
    AgentEventType,
    AgentSettings,
    MessageRole,
    Thread,
    ThreadStatus,
)
from backend.app.services import AgentRunner, ThreadAlreadyRunningError


class _SlowLiveFakeAdapter(FakeAdapter):
    name = "slow-live-fake"
    display_name = "Slow Live Fake"

    def __init__(self) -> None:
        super().__init__(step_delay=0.2)


class _CrashingLiveAdapter(AgentAdapter):
    name = "crash-live-fake"
    display_name = "Crashing Live Fake"
    capabilities = AgentCapabilities(supports_streaming=True, supports_stop=True)

    async def start(
        self,
        prompt: str,
        workspace: str,
        settings: AgentSettings,
        *,
        agent_session_id: str | None = None,
        thread_id: str = "default",
        run_id: str = "default",
    ) -> None:
        self._thread_id = thread_id
        self._run_id = run_id

    async def stream_events(self) -> AsyncIterator[AgentEvent]:
        yield AgentEvent(
            thread_id=self._thread_id,
            run_id=self._run_id,
            type=AgentEventType.STATUS,
            text="Starting before crash",
        )
        raise RuntimeError("Live crash test")

    async def stop(self) -> None:
        return None


async def test_sqlite_runner_streaming_cursor_stop_double_start_and_crash(
    tmp_path: Path,
) -> None:
    """Integration test against a persistent on-disk SQLite database."""
    settings = Settings(_env_file=None, allowed_workspace_roots=[str(tmp_path)])
    db_path = tmp_path / "runner-integration.sqlite3"
    database = SQLiteDatabase(db_path)
    await database.initialize()
    thread_repo = ThreadRepository(database)
    message_repo = MessageRepository(database)
    event_store = SQLiteEventStore(database)
    run_repo = RunRepository(database)
    registry = AgentRegistry()
    registry.register(FakeAdapter)
    registry.register(_SlowLiveFakeAdapter)
    registry.register(_CrashingLiveAdapter)

    runner = AgentRunner(
        thread_repo=thread_repo,
        message_repo=message_repo,
        event_store=event_store,
        run_repo=run_repo,
        registry=registry,
        settings=settings,
    )

    # 1. Normal streaming run + opaque cursor + persisted assistant message
    t1 = await thread_repo.create(
        Thread(id=f"live-{uuid4().hex[:8]}", agent="fake", workspace=str(tmp_path))
    )
    run_id = await runner.start_run(t1.id, "Live test prompt")
    await runner.wait_for_run(t1.id, timeout=5.0)

    t1_after = await thread_repo.get(t1.id)
    assert t1_after is not None
    assert t1_after.status == ThreadStatus.IDLE
    assert t1_after.active_run_id is None

    msgs = await message_repo.list_by_thread(t1.id)
    assert len(msgs) == 1
    assert msgs[0].role == MessageRole.ASSISTANT
    assert msgs[0].run_id == run_id
    assert "Live test prompt" in msgs[0].content

    all_events = await runner.list_events(t1.id)
    assert len(all_events) == 5
    assert all_events[0].id == "e1:1"
    tail_events = await runner.list_events(t1.id, after=all_events[1].id)
    assert len(tail_events) == 3
    assert await runner.list_events(t1.id, after=all_events[-1].id) == []

    # 2. Double-start rejected + clean stop
    t2 = await thread_repo.create(
        Thread(
            id=f"live-{uuid4().hex[:8]}",
            agent="slow-live-fake",
            workspace=str(tmp_path),
        )
    )
    await runner.start_run(t2.id, "Slow live run")
    with pytest.raises(ThreadAlreadyRunningError):
        await runner.start_run(t2.id, "Duplicate run")

    await asyncio.sleep(0.25)
    stopped = await runner.stop_run(t2.id)
    assert stopped.status == ThreadStatus.STOPPED
    assert stopped.active_run_id is None

    # 3. Crashing adapter sets thread status to error
    t3 = await thread_repo.create(
        Thread(
            id=f"live-{uuid4().hex[:8]}",
            agent="crash-live-fake",
            workspace=str(tmp_path),
        )
    )
    await runner.start_run(t3.id, "Crash live run")
    await runner.wait_for_run(t3.id, timeout=5.0)

    t3_after = await thread_repo.get(t3.id)
    assert t3_after is not None
    assert t3_after.status == ThreadStatus.ERROR
    assert "Live crash test" in (t3_after.last_error or "")

    # 4. Reopen the same file with fresh objects: threads, messages, events persist
    await database.close()
    reopened = SQLiteDatabase(db_path)
    await reopened.initialize()
    reloaded_threads = ThreadRepository(reopened)
    reloaded_messages = MessageRepository(reopened)
    reloaded_events = SQLiteEventStore(reopened)
    t1_reloaded = await reloaded_threads.get(t1.id)
    assert t1_reloaded is not None
    assert t1_reloaded.status == ThreadStatus.IDLE
    assert len(await reloaded_messages.list_by_thread(t1.id)) == 1
    assert len(await reloaded_events.read(t1.id)) == 5
    await reopened.close()
