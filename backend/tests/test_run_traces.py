from datetime import datetime, timedelta, timezone

from backend.app.models import AgentEventType, RunTraceEvent
from backend.app.services.run_traces import derive_tool_calls


def test_derive_tool_calls_pairs_by_id_and_computes_duration() -> None:
    """Tool calls pair start/end events by ID, preserve metadata, and measure latency."""
    start = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
    end = start + timedelta(milliseconds=1250)
    events = [
        RunTraceEvent(
            seq=1,
            timestamp=start,
            type=AgentEventType.TOOL_START,
            tool_name="read_file",
            tool_input={"path": "README.md"},
            text="Read README.md",
            metadata={"tool_call_id": "tc-1", "kind": "read", "status": "in_progress"},
        ),
        RunTraceEvent(
            seq=2,
            timestamp=end,
            type=AgentEventType.TOOL_END,
            tool_name="read_file",
            tool_output="contents",
            metadata={"tool_call_id": "tc-1", "status": "completed"},
        ),
    ]

    calls = derive_tool_calls(events)

    assert len(calls) == 1
    call = calls[0]
    assert call.tool_call_id == "tc-1"
    assert call.tool_name == "read_file"
    assert call.tool_kind == "read"
    assert call.title == "Read README.md"
    assert call.input == {"path": "README.md"}
    assert call.output == "contents"
    assert call.status == "completed"
    assert call.duration_ms == 1250
    assert call.started_at == start
    assert call.ended_at == end
    assert call.is_error is False
    assert call.denied is False


def test_derive_tool_calls_marks_denied_and_error_and_handles_unpaired_events() -> None:
    """Declined or failed ends are flagged; unmatched events still produce call rows."""
    start = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
    events = [
        RunTraceEvent(
            seq=1,
            timestamp=start,
            type=AgentEventType.TOOL_START,
            tool_name="edit",
            metadata={"tool_call_id": "tc-denied", "kind": "edit"},
        ),
        RunTraceEvent(
            seq=2,
            timestamp=start + timedelta(milliseconds=40),
            type=AgentEventType.TOOL_END,
            tool_name="edit",
            tool_output="Declined by you",
            metadata={"tool_call_id": "tc-denied", "status": "failed", "denied": True},
        ),
        RunTraceEvent(
            seq=3,
            timestamp=start + timedelta(milliseconds=80),
            type=AgentEventType.TOOL_START,
            tool_name="bash",
            metadata={"status": "pending"},
        ),
        RunTraceEvent(
            seq=4,
            timestamp=start + timedelta(milliseconds=120),
            type=AgentEventType.TOOL_END,
            tool_name="bash",
            is_error=True,
            metadata={"status": "failed"},
        ),
        RunTraceEvent(
            seq=5,
            timestamp=start + timedelta(milliseconds=160),
            type=AgentEventType.TOOL_END,
            tool_name="orphan",
            tool_output="late end",
        ),
    ]

    calls = derive_tool_calls(events)

    assert [call.tool_name for call in calls] == ["edit", "bash", "orphan"]
    assert calls[0].denied is True
    assert calls[0].is_error is False
    assert calls[0].duration_ms == 40
    assert calls[1].duration_ms == 40
    assert calls[1].is_error is True
    assert calls[1].tool_call_id is None
    assert calls[2].output == "late end"
    assert calls[2].duration_ms == 0


def test_derive_tool_calls_returns_empty_for_no_tool_events() -> None:
    events = [
        RunTraceEvent(seq=1, type=AgentEventType.STATUS, text="only status"),
        RunTraceEvent(seq=2, type=AgentEventType.TEXT, text="hello"),
    ]
    assert derive_tool_calls(events) == []
