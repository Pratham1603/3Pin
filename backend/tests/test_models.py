import pytest
from pydantic import ValidationError

from backend.app.models import (
    AgentEvent,
    AgentEventType,
    AgentSettings,
    Message,
    MessageRole,
    Thread,
    ThreadStatus,
)


def test_thread_defaults() -> None:
    """Verify Thread defaults and status enum values."""
    thread = Thread()
    assert thread.id
    assert thread.title == "New thread"
    assert thread.agent == "fake"
    assert thread.workspace == "."
    assert thread.workspace_mode == "shared"
    assert thread.source_workspace is None
    assert thread.worktree_path is None
    assert thread.status == ThreadStatus.IDLE
    assert thread.agent_session_id is None
    assert thread.settings.timeout_seconds == 600
    assert thread.created_at.tzinfo is not None
    assert thread.updated_at.tzinfo is not None


def test_agent_settings_validation() -> None:
    """Verify AgentSettings enforces timeout bounds."""
    settings = AgentSettings(model="sonnet", timeout_seconds=120, extra_args=["--verbose"])
    assert settings.model == "sonnet"
    assert settings.timeout_seconds == 120
    assert settings.extra_args == ["--verbose"]

    with pytest.raises(ValidationError):
        AgentSettings(timeout_seconds=0)

    with pytest.raises(ValidationError):
        AgentSettings(timeout_seconds=3601)


def test_message_model() -> None:
    """Verify Message model stores role, thread_id, and content."""
    msg = Message(
        thread_id="thread-1",
        role=MessageRole.USER,
        content="Fix the bug",
    )
    assert msg.id
    assert msg.thread_id == "thread-1"
    assert msg.role == MessageRole.USER
    assert msg.content == "Fix the bug"


def test_agent_event_stream_round_trip() -> None:
    """Verify AgentEvent serializes to Redis Stream fields and back with stream ID."""
    event = AgentEvent(
        thread_id="thread-1",
        run_id="run-1",
        type=AgentEventType.TOOL_START,
        tool_name="read_file",
        tool_input={"path": "app.py"},
    )
    fields = event.to_stream_fields()
    assert list(fields.keys()) == ["payload"]

    restored = AgentEvent.from_stream_entry("1733700000000-0", fields)
    assert restored.id == "1733700000000-0"
    assert restored.thread_id == "thread-1"
    assert restored.run_id == "run-1"
    assert restored.type == AgentEventType.TOOL_START
    assert restored.tool_name == "read_file"
    assert restored.tool_input == {"path": "app.py"}
