import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import pytest

from backend.app.agents import AgentAdapter, AgentCapabilities, AgentRegistry, FakeAdapter
from backend.app.config import Settings
from backend.app.db.mongo import create_mongo_client, ping_mongo
from backend.app.db.redis_client import create_redis_client, ping_redis, thread_stream_key
from backend.app.db.repositories import MessageRepository, ThreadRepository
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


async def _connect_live_deps(tmp_path: Path):
    base = Settings(_env_file=".env")
    test_db_name = f"3pin_test_{uuid4().hex[:8]}"
    settings = Settings(
        _env_file=None,
        mongo_uri=base.mongo_uri,
        mongo_db=test_db_name,
        redis_url=base.redis_url,
        allowed_workspace_roots=[str(tmp_path)],
    )
    mongo_client = create_mongo_client(settings)
    redis_client = create_redis_client(settings)

    if not (await ping_mongo(mongo_client) and await ping_redis(redis_client)):
        await redis_client.aclose()
        await mongo_client.close()
        pytest.skip("Live MongoDB or Redis is not reachable")

    return settings, mongo_client, redis_client


async def test_live_runner_streaming_cursor_stop_double_start_and_crash(tmp_path: Path) -> None:
    """Integration test against real MongoDB and Redis Streams containers."""
    settings, mongo_client, redis_client = await _connect_live_deps(tmp_path)
    created_thread_ids: list[str] = []

    try:
        db = mongo_client[settings.mongo_db]
        thread_repo = ThreadRepository(db)
        message_repo = MessageRepository(db)
        registry = AgentRegistry()
        registry.register(FakeAdapter)
        registry.register(_SlowLiveFakeAdapter)
        registry.register(_CrashingLiveAdapter)

        runner = AgentRunner(
            thread_repo=thread_repo,
            message_repo=message_repo,
            redis_client=redis_client,
            registry=registry,
            settings=settings,
        )

        # 1. Normal streaming run + Redis cursor + MongoDB assistant message
        t1 = await thread_repo.create(
            Thread(id=f"live-{uuid4().hex[:8]}", agent="fake", workspace=str(tmp_path))
        )
        created_thread_ids.append(t1.id)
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
        assert all_events[0].id is not None
        tail_events = await runner.list_events(t1.id, after=all_events[1].id)
        assert len(tail_events) == 3
        assert await runner.list_events(t1.id, after=all_events[-1].id) == []

        # 2. Double-start rejected + clean stop
        t2 = await thread_repo.create(
            Thread(id=f"live-{uuid4().hex[:8]}", agent="slow-live-fake", workspace=str(tmp_path))
        )
        created_thread_ids.append(t2.id)
        await runner.start_run(t2.id, "Slow live run")
        with pytest.raises(ThreadAlreadyRunningError):
            await runner.start_run(t2.id, "Duplicate run")

        await asyncio.sleep(0.25)
        stopped = await runner.stop_run(t2.id)
        assert stopped.status == ThreadStatus.STOPPED
        assert stopped.active_run_id is None

        # 3. Crashing adapter sets thread status to error in MongoDB
        t3 = await thread_repo.create(
            Thread(id=f"live-{uuid4().hex[:8]}", agent="crash-live-fake", workspace=str(tmp_path))
        )
        created_thread_ids.append(t3.id)
        await runner.start_run(t3.id, "Crash live run")
        await runner.wait_for_run(t3.id, timeout=5.0)

        t3_after = await thread_repo.get(t3.id)
        assert t3_after is not None
        assert t3_after.status == ThreadStatus.ERROR
        assert "Live crash test" in (t3_after.last_error or "")
    finally:
        for tid in created_thread_ids:
            await redis_client.delete(thread_stream_key(tid))
        await mongo_client.drop_database(settings.mongo_db)
        await redis_client.aclose()
        await mongo_client.close()
