import asyncio

import pytest

from backend.app.agents import (
    AgentRegistry,
    FakeAdapter,
    UnknownAgentError,
    create_default_registry,
)
from backend.app.models import AgentEventType, AgentSettings


async def test_fake_adapter_streams_default_events() -> None:
    """Verify FakeAdapter emits status, tool, text, and done events in order."""
    adapter = FakeAdapter(step_delay=0.0)
    await adapter.start(
        "Explain this repo",
        "./demo",
        AgentSettings(model="demo-1"),
        thread_id="t1",
        run_id="r1",
    )

    events = [event async for event in adapter.stream_events()]
    types = [event.type for event in events]
    assert types == [
        AgentEventType.STATUS,
        AgentEventType.TOOL_START,
        AgentEventType.TOOL_END,
        AgentEventType.TEXT,
        AgentEventType.TEXT,
        AgentEventType.DONE,
    ]
    assert all(event.thread_id == "t1" and event.run_id == "r1" for event in events)
    assert "Explain this repo" in (events[3].text or "")


async def test_fake_adapter_error_prompt() -> None:
    """Verify FakeAdapter emits error and error-flagged done event when requested."""
    adapter = FakeAdapter(step_delay=0.0)
    await adapter.start("Please trigger [error]", ".", AgentSettings())

    events = [event async for event in adapter.stream_events()]
    assert [event.type for event in events] == [
        AgentEventType.STATUS,
        AgentEventType.ERROR,
        AgentEventType.DONE,
    ]
    assert events[1].is_error is True
    assert events[2].is_error is True


async def test_fake_adapter_stop_interrupts_stream() -> None:
    """Verify calling stop() halts FakeAdapter before emitting remaining events."""
    adapter = FakeAdapter(step_delay=0.2)
    await adapter.start("Long task", ".", AgentSettings())

    collected = []

    async def consume() -> None:
        async for event in adapter.stream_events():
            collected.append(event)
            if len(collected) == 1:
                await adapter.stop()

    await asyncio.wait_for(consume(), timeout=1.0)
    assert len(collected) == 1
    assert collected[0].type == AgentEventType.STATUS


async def test_fake_adapter_requires_start_before_stream() -> None:
    """Verify streaming without calling start() raises RuntimeError."""
    adapter = FakeAdapter()
    with pytest.raises(RuntimeError):
        async for _ in adapter.stream_events():
            pass


def test_registry_register_get_list_and_unknown() -> None:
    """Verify AgentRegistry lists capabilities and rejects unknown agent names."""
    registry = create_default_registry()
    agents = registry.list_agents()
    agent_names = [agent.name for agent in agents]
    assert "fake" in agent_names
    assert "opencode" in agent_names
    assert "antigravity" in agent_names
    fake_info = next(agent for agent in agents if agent.name == "fake")
    assert fake_info.capabilities.supports_stop is True
    assert isinstance(registry.create("fake"), FakeAdapter)

    empty = AgentRegistry()
    with pytest.raises(UnknownAgentError):
        empty.get("missing")
