import pytest
from pydantic import ValidationError

from backend.app.models import (
    AgentEvent,
    AgentEventType,
    AgentSettings,
    Message,
    MessageRole,
    RunRecord,
    RunSummary,
    RunTraceEvent,
    Thread,
    ThreadStatus,
    TokenUsage,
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


def test_token_usage_parses_acp_and_snake_case_fields() -> None:
    """TokenUsage accepts ACP camelCase usage and snake_case mappings."""
    usage = TokenUsage.from_mapping(
        {
            "inputTokens": 100,
            "outputTokens": 20,
            "totalTokens": 130,
            "thoughtTokens": 10,
            "cachedReadTokens": 25,
            "cachedWriteTokens": 0,
        }
    )
    assert usage is not None
    assert usage.input_tokens == 100
    assert usage.output_tokens == 20
    assert usage.total_tokens == 130
    assert usage.thought_tokens == 10
    assert usage.cached_read_tokens == 25
    assert usage.cached_write_tokens == 0

    snake = TokenUsage.from_mapping(
        {"input_tokens": 5, "output_tokens": 7, "total_tokens": 12}
    )
    assert snake is not None
    assert snake.total_tokens == 12
    derived_total = TokenUsage.from_mapping({"inputTokens": 4, "outputTokens": 6})
    assert derived_total is not None
    assert derived_total.total_tokens == 10
    assert TokenUsage.from_mapping(None) is None
    assert TokenUsage.from_mapping({}) is None
    assert TokenUsage.from_mapping({"inputTokens": -1, "outputTokens": True}) is None


def test_run_summary_from_record() -> None:
    """RunSummary reports event/tool counts and token metrics from a run record."""
    record = RunRecord(
        run_id="r1",
        thread_id="t1",
        agent="fake",
        workspace=".",
        prompt="hello",
        events=[
            RunTraceEvent(seq=1, type=AgentEventType.STATUS, text="starting"),
            RunTraceEvent(seq=2, type=AgentEventType.TOOL_START, tool_name="read"),
        ],
        token_usage=TokenUsage(input_tokens=3, output_tokens=4, total_tokens=7),
    )
    summary = RunSummary.from_record(record)
    assert summary.run_id == "r1"
    assert summary.thread_id == "t1"
    assert summary.outcome.value == "running"
    assert summary.event_count == 2
    assert summary.tool_call_count == 0
    assert summary.token_usage is not None
    assert summary.token_usage.total_tokens == 7
