import asyncio
import json
from pathlib import Path

import httpx
import pytest

from backend.app.agents import AgentRegistry, FakeAdapter
from backend.app.api import events as events_api
from backend.app.api.events import resolve_stream_cursor
from backend.app.config import Settings
from backend.app.main import create_app
from backend.app.models import AgentEvent, AgentEventType
from backend.app.services import AgentRunner
from backend.app.services.event_stream import format_sse_event, iter_thread_event_stream


def _event(seq: int | None, *, thread_id: str = "t1", text: str = "hello") -> AgentEvent:
    return AgentEvent(
        id=f"e1:{seq}" if seq is not None else None,
        thread_id=thread_id,
        run_id="r1",
        type=AgentEventType.TEXT,
        text=text,
    )


def _seq(cursor: str | None) -> int:
    if not cursor:
        return 0
    version, raw = cursor.split(":", 1)
    assert version == "e1"
    return int(raw)


class _PagedRunner:
    def __init__(self, events: list[AgentEvent]) -> None:
        self.events = events
        self.generation = 0
        self.calls: list[tuple[str | None, int]] = []
        self.wait_calls: list[tuple[str, int, float]] = []

    async def list_events(
        self, thread_id: str, *, after: str | None = None, count: int = 200
    ) -> list[AgentEvent]:
        self.calls.append((after, count))
        after_seq = _seq(after)
        return [
            event
            for event in self.events
            if int((event.id or "e1:0").split(":", 1)[1]) > after_seq
        ][:count]

    def event_generation(self, thread_id: str) -> int:
        return self.generation

    async def wait_for_event_change(
        self, thread_id: str, generation: int, *, timeout: float
    ) -> int:
        self.wait_calls.append((thread_id, generation, timeout))
        return self.generation


class _LiveRunner(_PagedRunner):
    def __init__(self) -> None:
        super().__init__([])
        self.condition = asyncio.Condition()

    async def wait_for_event_change(
        self, thread_id: str, generation: int, *, timeout: float
    ) -> int:
        async with self.condition:
            if self.generation == generation:
                await asyncio.wait_for(self.condition.wait(), timeout=timeout)
        return self.generation

    async def push(self, event: AgentEvent) -> None:
        self.events.append(event)
        self.generation += 1
        async with self.condition:
            self.condition.notify_all()


def test_format_sse_event_contains_id_event_and_json_data() -> None:
    """SSE frames use the event id, a named agent event, and JSON payload data."""
    event = _event(7, text="line one")
    frame = format_sse_event(event)
    lines = frame.splitlines()
    assert lines[0] == "id: e1:7"
    assert lines[1] == "event: agent"
    assert lines[2].startswith("data: ")
    payload = json.loads(lines[2][len("data: ") :])
    assert payload["id"] == "e1:7"
    assert payload["text"] == "line one"
    assert frame.endswith("\n\n")


def test_resolve_stream_cursor_prefers_last_event_id() -> None:
    """Last-Event-ID wins over query `after` unless it is missing or blank."""
    assert resolve_stream_cursor("e1:2", "e1:7") == "e1:7"
    assert resolve_stream_cursor("e1:2", None) == "e1:2"
    assert resolve_stream_cursor("e1:2", "   ") == "e1:2"
    assert resolve_stream_cursor(None, " e1:9 ") == "e1:9"


async def test_iter_stream_resumes_after_cursor_and_paginates() -> None:
    """The generator emits only events strictly after the cursor, across batches."""
    runner = _PagedRunner([_event(1), _event(2, text="two"), _event(3, text="three")])
    stream = iter_thread_event_stream(
        runner,  # type: ignore[arg-type]
        "t1",
        after="e1:1",
        heartbeat_seconds=0.05,
        batch_size=1,
    )
    try:
        first = await anext(stream)
        second = await anext(stream)
    finally:
        await stream.aclose()

    assert "id: e1:2" in first
    assert '"text":"two"' in first
    assert "id: e1:3" in second
    assert '"text":"three"' in second
    assert runner.calls[0] == ("e1:1", 1)
    assert runner.calls[1] == ("e1:2", 1)


async def test_iter_stream_emits_heartbeat_and_stops_when_disconnected() -> None:
    """Idle streams yield SSE comments on timeout and exit on disconnect."""
    runner = _PagedRunner([])
    checks = 0

    async def disconnected() -> bool:
        nonlocal checks
        checks += 1
        return checks >= 3

    stream = iter_thread_event_stream(
        runner,  # type: ignore[arg-type]
        "t1",
        after=None,
        heartbeat_seconds=0.01,
        is_disconnected=disconnected,
    )
    assert await anext(stream) == ": ping\n\n"
    with pytest.raises(StopAsyncIteration):
        await anext(stream)
    assert runner.wait_calls == [("t1", 0, 0.01)]


async def test_iter_stream_wakes_on_pushed_event() -> None:
    """A pushed event wakes an idle stream and is emitted promptly."""
    runner = _LiveRunner()
    stream = iter_thread_event_stream(
        runner,  # type: ignore[arg-type]
        "t1",
        after=None,
        heartbeat_seconds=5.0,
    )
    pending = asyncio.create_task(anext(stream))
    await asyncio.sleep(0.01)
    assert not pending.done()
    await runner.push(_event(1, text="live"))
    frame = await asyncio.wait_for(pending, timeout=1.0)
    await stream.aclose()
    assert "id: e1:1" in frame
    assert '"text":"live"' in frame


class _MemoryEventStore:
    def __init__(self) -> None:
        self.events: list[AgentEvent] = []

    async def append(self, event: AgentEvent) -> str:
        self.events.append(event)
        return event.id or f"e1:{len(self.events)}"


async def test_agent_runner_notifies_event_waiters_and_times_out(tmp_path: Path) -> None:
    """AgentRunner increments per-thread generation and wakes waiting stream tasks."""
    store = _MemoryEventStore()
    runner = AgentRunner(
        thread_repo=object(),  # type: ignore[arg-type]
        message_repo=object(),  # type: ignore[arg-type]
        event_store=store,  # type: ignore[arg-type]
        run_repo=object(),  # type: ignore[arg-type]
        registry=AgentRegistry(),
        settings=Settings(_env_file=None, allowed_workspace_roots=[str(tmp_path)]),
    )
    assert await runner.wait_for_event_change("t1", 0, timeout=0.01) == 0

    waiter = asyncio.create_task(
        runner.wait_for_event_change("t1", 0, timeout=1.0)
    )
    await asyncio.sleep(0.01)
    assert not waiter.done()
    await runner._push_event(_event(None))
    assert await asyncio.wait_for(waiter, timeout=1.0) == 1
    assert runner.event_generation("t1") == 1
    assert runner.event_generation("other") == 0
    assert len(store.events) == 1


def _build_stream_app(tmp_path: Path):
    registry = AgentRegistry()
    registry.register(FakeAdapter)
    settings = Settings(
        _env_file=None,
        allowed_workspace_roots=[str(tmp_path)],
        data_dir=str(tmp_path / "data"),
        api_token="api-token",
        sse_heartbeat_seconds=1.5,
    )
    return create_app(settings, registry=registry)


async def test_sse_route_headers_cursor_precedence_and_auth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The SSE route returns streaming headers, passes the chosen cursor, and requires auth."""
    app = _build_stream_app(tmp_path)
    captured: dict[str, object] = {}
    frame = "id: e1:8\nevent: agent\ndata: {}\n\n"

    async def fake_stream(runner, thread_id, *, after, heartbeat_seconds, is_disconnected):
        captured["thread_id"] = thread_id
        captured["after"] = after
        captured["heartbeat_seconds"] = heartbeat_seconds
        captured["is_disconnected"] = is_disconnected
        yield frame

    monkeypatch.setattr(events_api, "iter_thread_event_stream", fake_stream)
    headers = {"Authorization": "Bearer api-token"}

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8000",
        ) as client,
    ):
        created = await client.post(
            "/api/threads",
            json={"agent": "fake", "workspace": str(tmp_path)},
            headers=headers,
        )
        assert created.status_code == 201
        thread_id = created.json()["id"]

        response = await client.get(
            f"/api/threads/{thread_id}/events/stream",
            params={"after": "e1:2"},
            headers={**headers, "Last-Event-ID": "e1:7"},
        )
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["cache-control"] == "no-cache"
        assert response.headers["x-accel-buffering"] == "no"
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.text == frame
        assert captured["thread_id"] == thread_id
        assert captured["after"] == "e1:7"
        assert captured["heartbeat_seconds"] == 1.5
        assert callable(captured["is_disconnected"])

        # Without Last-Event-ID the `after` query cursor is used.
        captured.clear()
        response = await client.get(
            f"/api/threads/{thread_id}/events/stream",
            params={"after": "e1:2"},
            headers=headers,
        )
        assert response.status_code == 200
        assert captured["after"] == "e1:2"

        captured.clear()
        unauth = await client.get(
            f"/api/threads/{thread_id}/events/stream",
            params={"after": "e1:2"},
        )
        assert unauth.status_code == 401
        assert captured == {}

        missing = await client.get(
            "/api/threads/missing/events/stream",
            headers=headers,
        )
        assert missing.status_code == 404
        assert missing.headers["cache-control"] == "no-store"
