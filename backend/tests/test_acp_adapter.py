import asyncio
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from backend.app.agents import (
    AcpAdapter,
    AcpAgentConfig,
    AgentCapabilities,
    AgentRegistry,
    parse_acp_notification,
    resolve_command,
)
from backend.app.models import AgentEventType, AgentSettings

FAKE_ACP_SCRIPT = str(Path(__file__).resolve().parent / "fixtures" / "fake_acp_agent.py")


def make_fake_acp_config(*, hang_init: bool = False, init_timeout: float = 10.0) -> AcpAgentConfig:
    """Build an AcpAgentConfig pointing to the local fake ACP subprocess script."""
    args = [FAKE_ACP_SCRIPT]
    if hang_init:
        args.append("--hang-init")
    return AcpAgentConfig(
        id="fake-acp",
        display_name="Fake ACP Agent",
        command=sys.executable,
        args=args,
        capabilities=AgentCapabilities(
            supports_streaming=True,
            supports_stop=True,
            supports_approvals=False,
            supports_model_selection=False,
            supports_resume=False,
        ),
        init_timeout_seconds=init_timeout,
        stop_timeout_seconds=2.0,
    )


def test_resolve_command_and_missing_binary() -> None:
    """Verify resolve_command finds executables and rejects unknown commands."""
    resolved_py = resolve_command(sys.executable)
    assert Path(resolved_py).is_file()

    if shutil.which("npx") is not None:
        resolved_npx = resolve_command("npx")
        assert Path(resolved_npx).is_file()

    with pytest.raises(FileNotFoundError):
        resolve_command("definitely-not-a-real-agent-binary-xyz")


async def test_acp_adapter_streams_events_over_stdio_subprocess() -> None:
    """Verify AcpAdapter performs handshake, opens session, and maps streaming updates."""
    adapter = AcpAdapter(make_fake_acp_config())
    await adapter.start(
        "Summarize README [plan]",
        os.getcwd(),
        AgentSettings(timeout_seconds=10),
        thread_id="t-acp",
        run_id="r-1",
    )

    events = [event async for event in adapter.stream_events()]
    types = [event.type for event in events]
    assert AgentEventType.STATUS in types
    assert AgentEventType.TOOL_START in types
    assert AgentEventType.TOOL_END in types
    assert AgentEventType.TEXT in types
    assert types[-1] == AgentEventType.DONE
    assert events[-1].is_error is False

    tool_start = next(e for e in events if e.type == AgentEventType.TOOL_START)
    assert tool_start.tool_name == "read_file"
    assert tool_start.tool_input == {"path": "README.md"}

    tool_end = next(e for e in events if e.type == AgentEventType.TOOL_END)
    assert tool_end.tool_output == "# AgentHub"

    full_text = "".join(e.text or "" for e in events if e.type == AgentEventType.TEXT)
    assert "Hello from ACP." in full_text
    assert "Summarize README [plan]" in full_text


async def test_acp_adapter_stop_sends_cancel() -> None:
    """Verify stop() sends ACP session/cancel and terminates cleanly."""
    adapter = AcpAdapter(make_fake_acp_config())
    await adapter.start(
        "[slow]",
        os.getcwd(),
        AgentSettings(timeout_seconds=10),
        thread_id="t-acp",
        run_id="r-stop",
    )

    collected = []
    async for event in adapter.stream_events():
        collected.append(event)
        if event.type == AgentEventType.TEXT:
            await adapter.stop()

    assert collected[-1].type == AgentEventType.DONE
    assert collected[-1].is_error is False
    assert collected[-1].metadata.get("stop_reason") == "cancelled"


async def test_acp_adapter_handles_crashing_process() -> None:
    """Verify a crashing ACP subprocess emits error and done(is_error=True)."""
    adapter = AcpAdapter(make_fake_acp_config())
    await adapter.start(
        "[crash]",
        os.getcwd(),
        AgentSettings(timeout_seconds=10),
        thread_id="t-acp",
        run_id="r-crash",
    )

    events = [event async for event in adapter.stream_events()]
    assert any(e.type == AgentEventType.ERROR for e in events)
    assert events[-1].type == AgentEventType.DONE
    assert events[-1].is_error is True


async def test_acp_adapter_handles_prompt_timeout() -> None:
    """Verify prompt timeout emits error, done(is_error=True), and terminates subprocess."""
    adapter = AcpAdapter(make_fake_acp_config())
    await adapter.start(
        "[hang]",
        os.getcwd(),
        AgentSettings(timeout_seconds=1),
        thread_id="t-acp",
        run_id="r-timeout",
    )

    events = await asyncio.wait_for(_collect_all(adapter), timeout=8.0)
    error_event = next(e for e in events if e.type == AgentEventType.ERROR)
    assert "timed out" in (error_event.text or "").lower()
    assert events[-1].type == AgentEventType.DONE
    assert events[-1].is_error is True


async def test_acp_adapter_handles_initialize_timeout() -> None:
    """Verify initialize handshake timeout emits error and done(is_error=True)."""
    adapter = AcpAdapter(make_fake_acp_config(hang_init=True, init_timeout=0.3))
    await adapter.start(
        "Hello",
        os.getcwd(),
        AgentSettings(timeout_seconds=10),
        thread_id="t-acp",
        run_id="r-init-timeout",
    )

    events = await asyncio.wait_for(_collect_all(adapter), timeout=8.0)
    assert any(e.type == AgentEventType.ERROR for e in events)
    assert events[-1].type == AgentEventType.DONE
    assert events[-1].is_error is True


async def _collect_all(adapter: AcpAdapter) -> list:
    return [event async for event in adapter.stream_events()]


def test_parse_acp_notification_replay() -> None:
    """Verify raw ACP session/update JSON-RPC payloads map to AgentEvents."""
    msg_update = {
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {
            "sessionId": "sess-1",
            "update": {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": "Chunk 1"},
            },
        },
    }
    events = parse_acp_notification(msg_update, thread_id="t1", run_id="r1")
    assert len(events) == 1
    assert events[0].type == AgentEventType.TEXT
    assert events[0].text == "Chunk 1"

    failed_tool = {
        "sessionId": "sess-1",
        "update": {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "tc-9",
            "name": "run_tests",
            "status": "failed",
            "rawOutput": "exit code 1",
        },
    }
    tool_events = parse_acp_notification(failed_tool, thread_id="t1", run_id="r1")
    assert len(tool_events) == 1
    assert tool_events[0].type == AgentEventType.TOOL_END
    assert tool_events[0].is_error is True
    assert tool_events[0].tool_output == "exit code 1"


async def test_acp_adapter_denies_permission_without_hanging() -> None:
    """Verify request_permission is denied immediately, emits DENIED tool_end, and finishes."""
    adapter = AcpAdapter(make_fake_acp_config())
    await adapter.start(
        "Please edit [ask]",
        os.getcwd(),
        AgentSettings(timeout_seconds=10),
        thread_id="t-perm",
        run_id="r-perm",
    )

    events = await asyncio.wait_for(_collect_all(adapter), timeout=8.0)
    denied = next(e for e in events if e.type == AgentEventType.TOOL_END)
    assert denied.tool_name == "edit"
    assert denied.is_error is True
    assert denied.metadata.get("denied") is True
    assert "denied" in (denied.tool_output or "").lower()

    text = "".join(e.text or "" for e in events if e.type == AgentEventType.TEXT)
    assert "Permission outcome: cancelled" in text
    assert events[-1].type == AgentEventType.DONE
    assert events[-1].is_error is False


def _replay_fixture(filename: str) -> tuple[list, list[str]]:
    path = Path(__file__).resolve().parent / "fixtures" / "acp" / filename
    events = []
    stop_reasons: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        msg = record["message"]
        if record["direction"] == "incoming" and msg.get("method") == "session/update":
            events.extend(parse_acp_notification(msg, thread_id="t-replay", run_id="r-replay"))
        elif record["direction"] == "incoming" and isinstance(msg.get("result"), dict):
            if "stopReason" in msg["result"]:
                stop_reasons.append(msg["result"]["stopReason"])
    return events, stop_reasons


def test_replay_opencode_text_fixture() -> None:
    """Replay real OpenCode text-only ACP capture through the parser."""
    events, stop_reasons = _replay_fixture("opencode_text.jsonl")
    assert stop_reasons == ["end_turn"]
    assert [e.type for e in events] == [AgentEventType.TEXT, AgentEventType.STATUS]
    assert events[0].text == "Hi!"
    assert events[1].metadata.get("kind") == "usage"


def test_replay_opencode_tool_fixture() -> None:
    """Replay real OpenCode read-only tool ACP capture through the parser."""
    events, stop_reasons = _replay_fixture("opencode_tool.jsonl")
    assert stop_reasons == ["end_turn"]
    assert any(e.type == AgentEventType.TOOL_START and e.tool_name == "read" for e in events)
    tool_end = next(e for e in events if e.type == AgentEventType.TOOL_END)
    assert tool_end.tool_output == "# Sandbox"
    assert tool_end.is_error is False

    text = "".join(e.text or "" for e in events if e.type == AgentEventType.TEXT)
    assert "README.md" in text


def test_replay_opencode_permission_fixture() -> None:
    """Replay real OpenCode edit ACP capture (thoughts, bash, read, edit, usage)."""
    events, stop_reasons = _replay_fixture("opencode_permission.jsonl")
    assert stop_reasons == ["end_turn"]
    thoughts = [e for e in events if e.type == AgentEventType.THOUGHT]
    assert len(thoughts) == 469
    tool_starts = [e for e in events if e.type == AgentEventType.TOOL_START]
    assert [t.tool_name for t in tool_starts] == ["bash", "read", "edit"]
    tool_ends = [e for e in events if e.type == AgentEventType.TOOL_END]
    assert any("Edit applied successfully." in (t.tool_output or "") for t in tool_ends)


def test_registry_registers_acp_agent_entries() -> None:
    """Verify AgentRegistry stores ACP configs and validates agent names."""
    registry = AgentRegistry()
    cfg = make_fake_acp_config()
    registry.register_acp(cfg)

    agents = registry.list_agents()
    assert len(agents) == 1
    assert agents[0].name == "fake-acp"
    assert agents[0].display_name == "Fake ACP Agent"
    assert registry.validate_name("fake-acp") == "fake-acp"

    adapter = registry.create("fake-acp")
    assert isinstance(adapter, AcpAdapter)
