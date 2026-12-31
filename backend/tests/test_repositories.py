import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

from backend.app.db.repositories import (
    MessageRepository,
    RunRepository,
    ThreadRepository,
)
from backend.app.db.sqlite import EVENT_RETENTION, SQLiteDatabase, SQLiteEventStore
from backend.app.models import (
    AgentEvent,
    AgentEventType,
    AgentSettings,
    Message,
    MessageRole,
    RunOutcome,
    RunRecord,
    RunTraceEvent,
    Thread,
    ThreadStatus,
    TokenUsage,
)


async def _make_database(tmp_path: Path) -> SQLiteDatabase:
    database = SQLiteDatabase(tmp_path / "3pin-test.sqlite3")
    await database.initialize()
    return database


async def test_thread_repository_create_get_list(tmp_path: Path) -> None:
    """Verify creating, fetching, and ordering threads by updated_at desc."""
    database = await _make_database(tmp_path)
    repo = ThreadRepository(database)

    t1_time = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
    t2_time = t1_time + timedelta(minutes=5)

    t1 = Thread(id="t1", title="First", created_at=t1_time, updated_at=t1_time)
    t2 = Thread(
        id="t2",
        title="Second",
        agent="claude_code",
        created_at=t2_time,
        updated_at=t2_time,
    )

    await repo.create(t1)
    await repo.create(t2)

    fetched = await repo.get("t1")
    assert fetched is not None
    assert fetched.title == "First"
    assert await repo.get("missing") is None

    listed = await repo.list()
    assert [t.id for t in listed] == ["t2", "t1"]
    assert [t.id for t in await repo.list(limit=1)] == ["t2"]
    await database.close()


async def test_thread_repository_update_and_clear_nullable_fields(tmp_path: Path) -> None:
    """Verify updating thread fields and explicitly clearing nullable fields."""
    database = await _make_database(tmp_path)
    repo = ThreadRepository(database)

    old_time = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
    thread = Thread(
        id="t1",
        title="Initial",
        agent="fake",
        workspace="./app",
        status=ThreadStatus.RUNNING,
        active_run_id="run-1",
        last_error="previous error",
        created_at=old_time,
        updated_at=old_time,
    )
    await repo.create(thread)

    updated = await repo.update(
        "t1",
        title="Renamed",
        agent="claude_code",
        workspace="./other",
        status=ThreadStatus.IDLE,
        settings=AgentSettings(model="sonnet", timeout_seconds=300),
        active_run_id=None,
        last_error=None,
    )
    assert updated is not None
    assert updated.title == "Renamed"
    assert updated.agent == "claude_code"
    assert updated.workspace == "./other"
    assert updated.status == ThreadStatus.IDLE
    assert updated.settings.model == "sonnet"
    assert updated.settings.timeout_seconds == 300
    assert updated.active_run_id is None
    assert updated.last_error is None
    assert updated.updated_at > old_time

    assert await repo.update("nonexistent", title="Nope") is None
    await database.close()


async def test_clear_pending_approval_does_not_clear_a_newer_request(
    tmp_path: Path,
) -> None:
    """Answering request 1 must not erase a request 2 that already arrived."""
    from backend.app.models import PendingApproval

    database = await _make_database(tmp_path)
    repo = ThreadRepository(database)
    await repo.create(Thread(id="t-approval"))
    await repo.update(
        "t-approval",
        awaiting_approval=True,
        pending_approval=PendingApproval(request_id="req-1", title="First"),
    )

    cleared = await repo.clear_pending_approval("t-approval", "req-1")
    assert cleared is not None
    assert cleared.awaiting_approval is False
    assert cleared.pending_approval is None

    await repo.update(
        "t-approval",
        awaiting_approval=True,
        pending_approval=PendingApproval(request_id="req-2", title="Second"),
    )
    stale = await repo.clear_pending_approval("t-approval", "req-1")
    assert stale is not None
    assert stale.awaiting_approval is True
    assert stale.pending_approval is not None
    assert stale.pending_approval.request_id == "req-2"
    await database.close()


async def test_thread_repository_recovers_running_and_awaiting_threads(
    tmp_path: Path,
) -> None:
    """Interrupted runs and pending approvals are reconciled to stopped."""
    database = await _make_database(tmp_path)
    repo = ThreadRepository(database)
    running = await repo.create(
        Thread(
            id="running",
            status=ThreadStatus.RUNNING,
            active_run_id="run-1",
            awaiting_approval=True,
        )
    )
    awaiting = await repo.create(Thread(id="awaiting", awaiting_approval=True))
    idle = await repo.create(Thread(id="idle"))

    recovered = await repo.recover_interrupted_runs()

    assert set(recovered) == {running.id, awaiting.id}
    for thread_id in (running.id, awaiting.id):
        thread = await repo.get(thread_id)
        assert thread is not None
        assert thread.status == ThreadStatus.STOPPED
        assert thread.active_run_id is None
        assert thread.awaiting_approval is False
        assert thread.last_error == "Backend restarted while this run was active."
    idle_after = await repo.get(idle.id)
    assert idle_after is not None
    assert idle_after.status == ThreadStatus.IDLE
    assert idle_after.last_error is None
    await database.close()


async def test_run_repository_crud_ordering_cascade_and_recovery(tmp_path: Path) -> None:
    """Run traces persist, list newest first, cascade on thread delete, and recover."""
    database = await _make_database(tmp_path)
    threads = ThreadRepository(database)
    runs = RunRepository(database)
    await threads.create(Thread(id="t1"))
    await threads.create(Thread(id="t2"))

    base = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
    first = RunRecord(
        run_id="r1",
        thread_id="t1",
        agent="fake",
        workspace=".",
        started_at=base,
        completed_at=base + timedelta(milliseconds=250),
        duration_ms=250,
        outcome=RunOutcome.COMPLETED,
        token_usage=TokenUsage(input_tokens=1, output_tokens=2, total_tokens=3),
        events=[
            RunTraceEvent(seq=1, type=AgentEventType.STATUS, text="working"),
            RunTraceEvent(
                seq=2,
                type=AgentEventType.TOOL_START,
                tool_name="read_file",
                metadata={"tool_call_id": "tc1"},
            ),
            RunTraceEvent(
                seq=3,
                type=AgentEventType.TOOL_END,
                tool_name="read_file",
                metadata={"tool_call_id": "tc1", "status": "completed"},
            ),
        ],
    )
    second = RunRecord(
        run_id="r2",
        thread_id="t2",
        agent="fake",
        workspace=".",
        started_at=base + timedelta(minutes=1),
        outcome=RunOutcome.RUNNING,
    )
    await runs.save(first)
    await runs.save(second)
    saved = await runs.get("r1")
    assert saved is not None
    assert saved.outcome == RunOutcome.COMPLETED
    assert saved.token_usage is not None
    assert saved.token_usage.total_tokens == 3
    assert saved.events[0].text == "working"

    listed = await runs.list()
    assert [record.run_id for record in listed] == ["r2", "r1"]
    summaries = await runs.list_summaries(limit=1)
    assert [summary.run_id for summary in summaries] == ["r2"]

    recovered = await runs.recover_interrupted_runs()
    assert recovered == ["r2"]
    recovered_record = await runs.get("r2")
    assert recovered_record is not None
    assert recovered_record.outcome == RunOutcome.ERROR
    assert recovered_record.completed_at is not None
    assert "restarted" in (recovered_record.error or "").lower()

    assert await runs.delete_by_thread("t1") == 1
    assert await runs.get("r1") is None
    await runs.save(first.model_copy(update={"thread_id": "t1"}))
    assert await threads.delete("t1") is True
    assert await runs.get("r1") is None
    await database.close()


async def test_message_repository_append_and_list_chronological(tmp_path: Path) -> None:
    """Verify messages are appended, isolated by thread, and ordered chronologically."""
    database = await _make_database(tmp_path)
    threads = ThreadRepository(database)
    repo = MessageRepository(database)
    await threads.create(Thread(id="t1"))
    await threads.create(Thread(id="t2"))

    base = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
    m2 = Message(
        id="m2",
        thread_id="t1",
        role=MessageRole.ASSISTANT,
        content="Done",
        agent="fake",
        run_id="r1",
        created_at=base + timedelta(seconds=10),
    )
    m1 = Message(
        id="m1",
        thread_id="t1",
        role=MessageRole.USER,
        content="Run tests",
        created_at=base,
    )
    other = Message(
        id="m3",
        thread_id="t2",
        role=MessageRole.USER,
        content="Other thread",
        created_at=base,
    )

    await repo.append(m2)
    await repo.append(m1)
    await repo.append(other)

    t1_messages = await repo.list_by_thread("t1")
    assert [m.id for m in t1_messages] == ["m1", "m2"]
    assert t1_messages[0].role == MessageRole.USER
    assert t1_messages[1].agent == "fake"

    limited = await repo.list_by_thread("t1", limit=1)
    assert [m.id for m in limited] == ["m1"]
    await database.close()


async def test_repositories_delete_thread_cascades_messages_and_events(
    tmp_path: Path,
) -> None:
    """Deleting a thread removes its messages and stored events."""
    database = await _make_database(tmp_path)
    threads = ThreadRepository(database)
    messages = MessageRepository(database)
    events = SQLiteEventStore(database)
    await threads.create(Thread(id="t1"))
    await threads.create(Thread(id="t2"))
    await messages.append(
        Message(thread_id="t1", role=MessageRole.USER, content="one")
    )
    await messages.append(
        Message(thread_id="t2", role=MessageRole.USER, content="two")
    )
    await events.append(
        AgentEvent(thread_id="t1", run_id="r1", type=AgentEventType.STATUS, text="hi")
    )
    await events.append(
        AgentEvent(thread_id="t2", run_id="r2", type=AgentEventType.STATUS, text="yo")
    )
    runs = RunRepository(database)
    await runs.save(
        RunRecord(run_id="r1", thread_id="t1", agent="fake", workspace=".")
    )
    await runs.save(
        RunRecord(run_id="r2", thread_id="t2", agent="fake", workspace=".")
    )

    assert await messages.delete_by_thread("t1") == 1
    assert await threads.delete("t1") is True
    assert await threads.delete("t1") is False
    assert await threads.get("t1") is None
    assert await threads.get("t2") is not None
    assert await messages.list_by_thread("t1") == []
    assert await events.read("t1") == []
    assert await runs.get("r1") is None
    assert await runs.get("r2") is not None
    assert [message.content for message in await messages.list_by_thread("t2")] == [
        "two"
    ]
    assert [event.text for event in await events.read("t2")] == ["yo"]
    await database.close()


async def test_sqlite_uses_wal_and_foreign_keys(tmp_path: Path) -> None:
    """Verify the SQLite store runs in WAL mode and enables foreign-key cascades."""
    database = await _make_database(tmp_path)
    journal_mode = await database.call(
        lambda conn: conn.execute("PRAGMA journal_mode").fetchone()[0]
    )
    foreign_keys = await database.call(
        lambda conn: conn.execute("PRAGMA foreign_keys").fetchone()[0]
    )
    assert str(journal_mode).lower() == "wal"
    assert foreign_keys == 1
    await database.close()


async def test_event_store_cursor_and_retention(tmp_path: Path, monkeypatch) -> None:
    """Verify opaque e1:<seq> cursors, after filtering, and bounded retention."""
    database = await _make_database(tmp_path)
    threads = ThreadRepository(database)
    event_store = SQLiteEventStore(database)
    await threads.create(Thread(id="t-events"))

    first_id = await event_store.append(
        AgentEvent(thread_id="t-events", run_id="r1", type=AgentEventType.TEXT, text="a")
    )
    second_id = await event_store.append(
        AgentEvent(thread_id="t-events", run_id="r1", type=AgentEventType.TEXT, text="b")
    )
    assert first_id == "e1:1"
    assert second_id == "e1:2"

    all_events = await event_store.read("t-events")
    assert [event.id for event in all_events] == ["e1:1", "e1:2"]
    assert [event.text for event in all_events] == ["a", "b"]

    after_first = await event_store.read("t-events", after=first_id)
    assert [event.id for event in after_first] == ["e1:2"]
    assert await event_store.read("t-events", after=second_id) == []
    assert await event_store.read("t-events", after="not-a-cursor") == []
    assert await event_store.read("t-events", after="v9:1") == []
    assert await event_store.read("t-events", count=0) == []

    monkeypatch.setattr("backend.app.db.sqlite.EVENT_RETENTION", 3)
    for text in ("c", "d", "e"):
        await event_store.append(
            AgentEvent(
                thread_id="t-events",
                run_id="r1",
                type=AgentEventType.TEXT,
                text=text,
            )
        )
    retained = await event_store.read("t-events")
    assert [event.id for event in retained] == ["e1:3", "e1:4", "e1:5"]
    assert [event.text for event in retained] == ["c", "d", "e"]
    assert EVENT_RETENTION == 5000

    await event_store.delete_thread("t-events")
    assert await event_store.read("t-events") == []
    await database.close()


async def test_event_store_concurrent_writer_and_poller(tmp_path: Path) -> None:
    """A writer and a poller can run concurrently without losing or duplicating events."""
    database = await _make_database(tmp_path)
    threads = ThreadRepository(database)
    event_store = SQLiteEventStore(database)
    await threads.create(Thread(id="t-concurrent"))
    total = 40

    async def writer() -> None:
        for index in range(total):
            await event_store.append(
                AgentEvent(
                    thread_id="t-concurrent",
                    run_id="r1",
                    type=AgentEventType.TEXT,
                    text=f"chunk-{index}",
                )
            )
            await asyncio.sleep(0)

    async def poller() -> list[AgentEvent]:
        seen: list[AgentEvent] = []
        cursor: str | None = None
        deadline = asyncio.get_running_loop().time() + 10.0
        while len(seen) < total:
            if asyncio.get_running_loop().time() > deadline:
                raise AssertionError(
                    f"Poller timed out after {len(seen)} of {total} events"
                )
            batch = await event_store.read("t-concurrent", after=cursor, count=7)
            if batch:
                seen.extend(batch)
                cursor = batch[-1].id
            else:
                await asyncio.sleep(0.005)
        return seen

    writer_task = asyncio.create_task(writer())
    seen = await poller()
    await writer_task

    assert [event.text for event in seen] == [
        f"chunk-{index}" for index in range(total)
    ]
    assert [event.id for event in seen] == [
        f"e1:{index}" for index in range(1, total + 1)
    ]
    assert len({event.id for event in seen}) == total
    assert await event_store.read("t-concurrent", after=seen[-1].id) == []
    await database.close()
