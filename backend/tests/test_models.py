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


def test_agent_event_json_round_trip() -> None:
    """Verify AgentEvent serializes to JSON and back with an optional opaque ID."""
    event = AgentEvent(
        thread_id="thread-1",
        run_id="run-1",
        type=AgentEventType.TOOL_START,
        tool_name="read_file",
        tool_input={"path": "app.py"},
    )
    restored = AgentEvent.model_validate_json(event.model_dump_json())
    assert restored.id is None
    assert restored.thread_id == "thread-1"
    assert restored.run_id == "run-1"
    assert restored.type == AgentEventType.TOOL_START
    assert restored.tool_name == "read_file"
    assert restored.tool_input == {"path": "app.py"}

    with_id = event.model_copy(update={"id": "e1:42"})
    assert AgentEvent.model_validate_json(with_id.model_dump_json()).id == "e1:42"
