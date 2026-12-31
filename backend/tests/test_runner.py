import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from backend.app.agents import (
    AcpAgentConfig,
    AgentAdapter,
    AgentCapabilities,
    AgentRegistry,
    FakeAdapter,
)
from backend.app.config import Settings
from backend.app.db.repositories import MessageRepository, RunRepository, ThreadRepository
from backend.app.db.sqlite import SQLiteDatabase, SQLiteEventStore
from backend.app.models import (
    AgentEvent,
    AgentEventType,
    AgentSettings,
    MessageRole,
    RunOutcome,
    Thread,
    ThreadStatus,
)
from backend.app.services import (
    AgentRunner,
    ApprovalAlreadyAnsweredError,
    ApprovalNotFoundError,
    ThreadAlreadyRunningError,
    WorkspaceValidationError,
    validate_workspace,
)


class _SlowFakeAdapter(FakeAdapter):
    name = "slow-fake"
    display_name = "Slow Fake"

    def __init__(self) -> None:
        super().__init__(step_delay=0.2)


class _HangFakeAdapter(FakeAdapter):
    name = "hang-fake"
    display_name = "Hang Fake"

    def __init__(self) -> None:
        super().__init__(step_delay=5.0)


class _SessionIdFakeAdapter(FakeAdapter):
    name = "session-id-fake"
    display_name = "Session ID Fake"

    @property
    def agent_session_id(self) -> str:
        return "fake-session-123"


class _UsageToolAdapter(AgentAdapter):
    name = "usage-tool-fake"
    display_name = "Usage Tool Fake"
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
            text="Starting traced run",
        )
        yield AgentEvent(
            thread_id=self._thread_id,
            run_id=self._run_id,
            type=AgentEventType.TOOL_START,
            tool_name="read_file",
            tool_input={"path": "README.md"},
            text="Read README.md",
            metadata={"tool_call_id": "tc-usage", "kind": "read", "status": "in_progress"},
        )
        await asyncio.sleep(0.03)
        yield AgentEvent(
            thread_id=self._thread_id,
            run_id=self._run_id,
            type=AgentEventType.TOOL_END,
            tool_name="read_file",
            tool_output="Read README.md successfully.",
            metadata={"tool_call_id": "tc-usage", "status": "completed"},
        )
        yield AgentEvent(
            thread_id=self._thread_id,
            run_id=self._run_id,
            type=AgentEventType.TEXT,
            text="Finished traced work.",
        )
        yield AgentEvent(
            thread_id=self._thread_id,
            run_id=self._run_id,
            type=AgentEventType.DONE,
            metadata={
                "stop_reason": "end_turn",
                "usage": {
                    "inputTokens": 11,
                    "outputTokens": 7,
                    "totalTokens": 18,
                    "thoughtTokens": 3,
                },
            },
        )

    async def stop(self) -> None:
        return None


class _CrashingAdapter(AgentAdapter):
    name = "crash-fake"
    display_name = "Crashing Fake"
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
            text="About to crash",
        )
        raise RuntimeError("Simulated adapter crash")

    async def stop(self) -> None:
        return None


async def _make_runner(
    workspace: Path,
    *,
    extra_adapters: list[type[AgentAdapter]] | None = None,
) -> tuple[AgentRunner, ThreadRepository, MessageRepository]:
    database = SQLiteDatabase(workspace / "runner-test.sqlite3")
    await database.initialize()
    thread_repo = ThreadRepository(database)
    message_repo = MessageRepository(database)
    event_store = SQLiteEventStore(database)
    run_repo = RunRepository(database)
    registry = AgentRegistry()
    registry.register(FakeAdapter)
    for cls in extra_adapters or []:
        registry.register(cls)
    settings = Settings(_env_file=None, allowed_workspace_roots=[str(workspace)])
    runner = AgentRunner(
        thread_repo=thread_repo,
        message_repo=message_repo,
        event_store=event_store,
        run_repo=run_repo,
        registry=registry,
        settings=settings,
    )
    return runner, thread_repo, message_repo


def test_validate_workspace_rules(tmp_path: Path) -> None:
    """Verify workspace validation allows subdirectories and blocks escapes."""
    allowed_root = tmp_path / "projects"
    sub = allowed_root / "app1"
    sub.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()

    assert validate_workspace(str(sub), [str(allowed_root)]) == sub.resolve()

    with pytest.raises(WorkspaceValidationError):
        validate_workspace(str(outside), [str(allowed_root)])

    with pytest.raises(WorkspaceValidationError):
        validate_workspace(str(allowed_root / "missing"), [str(allowed_root)])


async def test_runner_streams_events_and_persists_assistant_message(tmp_path: Path) -> None:
    """Verify FakeAdapter run streams to SQLite, persists assistant Message, and returns to idle."""
    runner, thread_repo, message_repo = await _make_runner(tmp_path)
    thread = await thread_repo.create(
        Thread(id="t1", agent="fake", workspace=str(tmp_path))
    )

    run_id = await runner.start_run(thread.id, "Say hello")
    await runner.wait_for_run(thread.id, timeout=5.0)

    updated = await thread_repo.get(thread.id)
    assert updated is not None
    assert updated.status == ThreadStatus.IDLE
    assert updated.active_run_id is None
    assert updated.last_error is None

    messages = await message_repo.list_by_thread(thread.id)
    assert len(messages) == 1
    assert messages[0].role == MessageRole.ASSISTANT
    assert messages[0].run_id == run_id
    assert "Say hello" in messages[0].content

    events = await runner.list_events(thread.id)
    assert [e.type for e in events] == [
        AgentEventType.STATUS,
        AgentEventType.TOOL_START,
        AgentEventType.TOOL_END,
        AgentEventType.TEXT,
        AgentEventType.DONE,
    ]
    assert "All scripted steps completed." in (events[3].text or "")
    first_id = events[0].id
    assert first_id is not None

    after_first = await runner.list_events(thread.id, after=first_id)
    assert [e.type for e in after_first] == [
        AgentEventType.TOOL_START,
        AgentEventType.TOOL_END,
        AgentEventType.TEXT,
        AgentEventType.DONE,
    ]
    assert await runner.list_events(thread.id, after=events[-1].id) == []


async def test_runner_persists_run_trace_tool_calls_and_token_usage(tmp_path: Path) -> None:
    """Completed runs persist trace events, derived tool latency, and token usage."""
    runner, thread_repo, _ = await _make_runner(
        tmp_path, extra_adapters=[_UsageToolAdapter]
    )
    thread = await thread_repo.create(
        Thread(id="t-traced", agent="usage-tool-fake", workspace=str(tmp_path))
    )

    run_id = await runner.start_run(thread.id, "Trace this run")
    await runner.wait_for_run(thread.id, timeout=5.0)

    run_repo = RunRepository(SQLiteDatabase(tmp_path / "runner-test.sqlite3"))
    record = await run_repo.get(run_id)
    assert record is not None
    assert record.thread_id == thread.id
    assert record.agent == "usage-tool-fake"
    assert record.workspace == str(tmp_path.resolve())
    assert record.prompt == "Trace this run"
    assert record.outcome == RunOutcome.COMPLETED
    assert record.completed_at is not None
    assert record.completed_at >= record.started_at
    assert record.duration_ms >= 0
    assert record.stop_reason == "end_turn"
    assert record.error is None

    assert [event.seq for event in record.events] == list(
        range(1, len(record.events) + 1)
    )
    assert [event.type for event in record.events] == [
        AgentEventType.STATUS,
        AgentEventType.TOOL_START,
        AgentEventType.TOOL_END,
        AgentEventType.TEXT,
        AgentEventType.DONE,
    ]
    elapsed = [event.elapsed_ms for event in record.events]
    assert elapsed == sorted(elapsed)
    assert all(event.timestamp.tzinfo is not None for event in record.events)
    assert record.events[-1].metadata["stop_reason"] == "end_turn"
    assert record.events[-1].metadata["usage"]["inputTokens"] == 11

    assert len(record.tool_calls) == 1
    tool_call = record.tool_calls[0]
    assert tool_call.tool_call_id == "tc-usage"
    assert tool_call.tool_name == "read_file"
    assert tool_call.tool_kind == "read"
    assert tool_call.status == "completed"
    assert tool_call.input == {"path": "README.md"}
    assert tool_call.output == "Read README.md successfully."
    assert tool_call.started_at <= tool_call.ended_at
    assert tool_call.duration_ms is not None and tool_call.duration_ms >= 0

    assert record.token_usage is not None
    assert record.token_usage.input_tokens == 11
    assert record.token_usage.output_tokens == 7
    assert record.token_usage.total_tokens == 18
    assert record.token_usage.thought_tokens == 3

    summaries = await run_repo.list_summaries()
    assert [summary.run_id for summary in summaries] == [run_id]
    assert summaries[0].event_count == len(record.events)
    assert summaries[0].tool_call_count == 1
    assert summaries[0].outcome == RunOutcome.COMPLETED


async def test_runner_persists_adapter_session_id(tmp_path: Path) -> None:
    """A returned adapter session ID is saved on its thread after the run."""
    runner, thread_repo, _ = await _make_runner(
        tmp_path, extra_adapters=[_SessionIdFakeAdapter]
    )
    thread = await thread_repo.create(
        Thread(
            id="t-session-id",
            agent="session-id-fake",
            workspace=str(tmp_path),
        )
    )

    await runner.start_run(thread.id, "Remember this session")
    await runner.wait_for_run(thread.id, timeout=5.0)

    updated = await thread_repo.get(thread.id)
    assert updated is not None
    assert updated.agent_session_id == "fake-session-123"


async def test_runner_rejects_double_start(tmp_path: Path) -> None:
    """Verify only one active run per thread is permitted."""
    runner, thread_repo, _ = await _make_runner(tmp_path, extra_adapters=[_SlowFakeAdapter])
    thread = await thread_repo.create(
        Thread(id="t-double", agent="slow-fake", workspace=str(tmp_path))
    )

    await runner.start_run(thread.id, "First prompt")
    try:
        with pytest.raises(ThreadAlreadyRunningError):
            await runner.start_run(thread.id, "Second prompt")
    finally:
        await runner.stop_run(thread.id)


async def test_runner_stop_cleanly_ends_run(tmp_path: Path) -> None:
    """Verify stop_run() terminates the run and marks thread stopped."""
    runner, thread_repo, _ = await _make_runner(tmp_path, extra_adapters=[_SlowFakeAdapter])
    thread = await thread_repo.create(
        Thread(id="t-stop", agent="slow-fake", workspace=str(tmp_path))
    )

    run_id = await runner.start_run(thread.id, "Long run")
    await asyncio.sleep(0.25)
    stopped = await runner.stop_run(thread.id)

    assert stopped.status == ThreadStatus.STOPPED
    assert stopped.active_run_id is None
    assert not runner.is_running(thread.id)

    events = await runner.list_events(thread.id)
    assert events[-1].type == AgentEventType.DONE
    assert events[-1].metadata.get("stop_reason") == "stopped"

    record = await RunRepository(SQLiteDatabase(tmp_path / "runner-test.sqlite3")).get(
        run_id
    )
    assert record is not None
    assert record.outcome == RunOutcome.STOPPED
    assert record.stop_reason == "stopped"
    assert record.completed_at is not None


async def test_runner_crashing_adapter_sets_error_status(tmp_path: Path) -> None:
    """Verify an adapter crash emits error+done and sets thread status to error."""
    runner, thread_repo, _ = await _make_runner(tmp_path, extra_adapters=[_CrashingAdapter])
    thread = await thread_repo.create(
        Thread(id="t-crash", agent="crash-fake", workspace=str(tmp_path))
    )

    run_id = await runner.start_run(thread.id, "Crash please")
    await runner.wait_for_run(thread.id, timeout=5.0)

    updated = await thread_repo.get(thread.id)
    assert updated is not None
    assert updated.status == ThreadStatus.ERROR
    assert updated.active_run_id is None
    assert "Simulated adapter crash" in (updated.last_error or "")

    events = await runner.list_events(thread.id)
    assert [e.type for e in events] == [
        AgentEventType.STATUS,
        AgentEventType.ERROR,
        AgentEventType.DONE,
    ]
    assert events[-1].is_error is True

    record = await RunRepository(SQLiteDatabase(tmp_path / "runner-test.sqlite3")).get(
        run_id
    )
    assert record is not None
    assert record.outcome == RunOutcome.ERROR
    assert "Simulated adapter crash" in (record.error or "")
    assert record.events[-1].type == AgentEventType.DONE


async def test_runner_timeout_sets_error_status(tmp_path: Path) -> None:
    """Verify runner timeout stops the adapter and marks thread error."""
    runner, thread_repo, _ = await _make_runner(tmp_path, extra_adapters=[_HangFakeAdapter])
    thread = await thread_repo.create(
        Thread(
            id="t-timeout",
            agent="hang-fake",
            workspace=str(tmp_path),
            settings=AgentSettings(timeout_seconds=1),
        )
    )

    run_id = await runner.start_run(thread.id, "Hang")
    await runner.wait_for_run(thread.id, timeout=5.0)

    updated = await thread_repo.get(thread.id)
    assert updated is not None
    assert updated.status == ThreadStatus.ERROR
    assert "timed out" in (updated.last_error or "").lower()

    events = await runner.list_events(thread.id)
    assert any(e.type == AgentEventType.ERROR for e in events)
    assert events[-1].type == AgentEventType.DONE
    assert events[-1].is_error is True

    record = await RunRepository(SQLiteDatabase(tmp_path / "runner-test.sqlite3")).get(
        run_id
    )
    assert record is not None
    assert record.outcome == RunOutcome.ERROR
    assert "timed out" in (record.error or "").lower()
    assert record.stop_reason == "timeout"


class _BurstThoughtAndTextAdapter(AgentAdapter):
    name = "burst-fake"
    display_name = "Burst Fake"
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
        # 50 single-token thought chunks (~300 chars total -> flushes at >=200 chars and on type switch)
        for _ in range(50):
            yield AgentEvent(
                thread_id=self._thread_id,
                run_id=self._run_id,
                type=AgentEventType.THOUGHT,
                text="think ",
            )
        # First text chunk followed by a >150ms pause so timer flush fires
        yield AgentEvent(
            thread_id=self._thread_id,
            run_id=self._run_id,
            type=AgentEventType.TEXT,
            text="Part 1. ",
        )
        await asyncio.sleep(0.22)
        yield AgentEvent(
            thread_id=self._thread_id,
            run_id=self._run_id,
            type=AgentEventType.TEXT,
            text="Part 2.",
        )
        yield AgentEvent(
            thread_id=self._thread_id,
            run_id=self._run_id,
            type=AgentEventType.DONE,
        )

    async def stop(self) -> None:
        return None


async def test_runner_batches_thought_and_text_chunks_and_excludes_thoughts_from_message(
    tmp_path: Path,
) -> None:
    """Verify consecutive thought/text chunks batch by size, timer, and type, without saving thoughts."""
    runner, thread_repo, message_repo = await _make_runner(
        tmp_path, extra_adapters=[_BurstThoughtAndTextAdapter]
    )
    thread = await thread_repo.create(
        Thread(id="t-batch", agent="burst-fake", workspace=str(tmp_path))
    )

    await runner.start_run(thread.id, "Batch test")
    await runner.wait_for_run(thread.id, timeout=5.0)

    events = await runner.list_events(thread.id)
    thought_events = [e for e in events if e.type == AgentEventType.THOUGHT]
    text_events = [e for e in events if e.type == AgentEventType.TEXT]

    # 50 thought chunks of "think " (300 chars) flush at ~200 chars -> 2 batched thought events
    assert len(thought_events) == 2
    assert "".join(e.text or "" for e in thought_events) == "think " * 50

    # Text chunks separated by 220ms (>150ms) flush into 2 separate text events
    assert len(text_events) == 2
    assert [e.text for e in text_events] == ["Part 1. ", "Part 2."]

    # Saved assistant message contains only TEXT, not THOUGHT
    messages = await message_repo.list_by_thread(thread.id)
    assert len(messages) == 1
    assert messages[0].content == "Part 1. Part 2."


async def _wait_for_pending_request(
    thread_repo: ThreadRepository, thread_id: str, timeout: float = 15.0
):
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        t = await thread_repo.get(thread_id)
        if t is not None and t.awaiting_approval and t.pending_approval is not None:
            return t.pending_approval
        await asyncio.sleep(0.05)
    raise AssertionError("Timed out waiting for pending_approval on thread")


async def test_runner_sequential_approvals_double_answer_and_stop(tmp_path: Path) -> None:
    """Verify runner sets awaiting_approval, handles sequential approvals, 409/404, and stop."""
    import sys

    fake_acp_script = str(Path(__file__).resolve().parent / "fixtures" / "fake_acp_agent.py")
    database = SQLiteDatabase(tmp_path / "runner-approval.sqlite3")
    await database.initialize()
    thread_repo = ThreadRepository(database)
    message_repo = MessageRepository(database)
    event_store = SQLiteEventStore(database)
    run_repo = RunRepository(database)
    registry = AgentRegistry()
    registry.register_acp(
        AcpAgentConfig(
            id="acp-approve",
            display_name="ACP Approve",
            command=sys.executable,
            args=[fake_acp_script],
            capabilities=AgentCapabilities(supports_streaming=True, supports_stop=True, supports_approvals=True),
            approval_timeout_seconds=10.0,
        )
    )
    settings = Settings(_env_file=None, allowed_workspace_roots=[str(tmp_path)])
    runner = AgentRunner(
        thread_repo=thread_repo,
        message_repo=message_repo,
        event_store=event_store,
        run_repo=run_repo,
        registry=registry,
        settings=settings,
    )

    # 1. Two sequential permission requests: approve first, decline second, reject double-answer
    t1 = await thread_repo.create(
        Thread(id="t-seq", agent="acp-approve", workspace=str(tmp_path))
    )
    await runner.start_run(t1.id, "[ask2]")

    with pytest.raises(ApprovalNotFoundError):
        await runner.submit_approval(t1.id, "nonexistent-req", "approve")

    req1 = await _wait_for_pending_request(thread_repo, t1.id)
    assert req1.tool_kind == "execute"
    await runner.submit_approval(t1.id, req1.request_id, "approve")

    with pytest.raises(ApprovalAlreadyAnsweredError):
        await runner.submit_approval(t1.id, req1.request_id, "decline")

    req2 = await _wait_for_pending_request(thread_repo, t1.id)
    assert req2.request_id != req1.request_id
    assert req2.tool_kind == "edit"
    await runner.submit_approval(t1.id, req2.request_id, "decline")

    await runner.wait_for_run(t1.id, timeout=8.0)
    t1_done = await thread_repo.get(t1.id)
    assert t1_done is not None
    assert t1_done.status == ThreadStatus.IDLE
    assert t1_done.awaiting_approval is False
    assert t1_done.pending_approval is None
    msgs = await message_repo.list_by_thread(t1.id)
    assert "Decisions: once, reject" in msgs[0].content

    # 2. stop_run while pending approval clears flag and ends cleanly
    t2 = await thread_repo.create(
        Thread(id="t-stop-perm", agent="acp-approve", workspace=str(tmp_path))
    )
    await runner.start_run(t2.id, "[ask]")
    await _wait_for_pending_request(thread_repo, t2.id)
    stopped = await runner.stop_run(t2.id)
    assert stopped.status == ThreadStatus.STOPPED
    assert stopped.awaiting_approval is False
    assert stopped.pending_approval is None

    # 3. Rejected edit completes as IDLE with a short note (not ERROR)
    t3 = await thread_repo.create(
        Thread(id="t-rej-edit", agent="acp-approve", workspace=str(tmp_path))
    )
    await runner.start_run(t3.id, "[ask_reject_edit]")
    req_edit = await _wait_for_pending_request(thread_repo, t3.id)
    assert req_edit.tool_kind == "edit"
    await runner.submit_approval(t3.id, req_edit.request_id, "decline")
    await runner.wait_for_run(t3.id, timeout=8.0)

    t3_done = await thread_repo.get(t3.id)
    assert t3_done is not None
    assert t3_done.status == ThreadStatus.IDLE
    assert t3_done.last_error is None
    t3_events = await runner.list_events(t3.id)
    denied_end = next(e for e in t3_events if e.type == AgentEventType.TOOL_END)
    assert denied_end.metadata.get("denied") is True
    assert denied_end.tool_output == "Declined by you"
    t3_msgs = await message_repo.list_by_thread(t3.id)
    assert len(t3_msgs) == 1
    assert "Declined by you (edit)." in t3_msgs[0].content

    # 4. Unrejected failed tool still ends as ERROR
    t4 = await thread_repo.create(
        Thread(id="t-true-fail", agent="acp-approve", workspace=str(tmp_path))
    )
    await runner.start_run(t4.id, "[tool_fail]")
    await runner.wait_for_run(t4.id, timeout=8.0)
    t4_done = await thread_repo.get(t4.id)
    assert t4_done is not None
    assert t4_done.status == ThreadStatus.ERROR
