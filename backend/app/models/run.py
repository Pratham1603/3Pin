from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from backend.app.models.events import AgentEventType
from backend.app.models.thread import utc_now


class RunOutcome(StrEnum):
    """Final outcome for a persisted agent run trace."""

    RUNNING = "running"
    COMPLETED = "completed"
    STOPPED = "stopped"
    ERROR = "error"


class TokenUsage(BaseModel):
    """Token usage reported by an agent for a single run."""

    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    thought_tokens: int | None = Field(default=None, ge=0)
    cached_read_tokens: int | None = Field(default=None, ge=0)
    cached_write_tokens: int | None = Field(default=None, ge=0)

    @classmethod
    def from_mapping(cls, data: Any) -> "TokenUsage | None":
        """Parse snake_case or ACP camelCase usage data, returning None if absent."""
        if not isinstance(data, dict):
            return None

        def _get(*keys: str) -> int | None:
            for key in keys:
                value = data.get(key)
                if isinstance(value, bool):
                    continue
                if isinstance(value, (int, float)) and value >= 0:
                    return int(value)
            return None

        input_tokens = _get("inputTokens", "input_tokens")
        output_tokens = _get("outputTokens", "output_tokens")
        total_tokens = _get("totalTokens", "total_tokens")
        thought_tokens = _get("thoughtTokens", "thought_tokens")
        cached_read_tokens = _get("cachedReadTokens", "cached_read_tokens")
        cached_write_tokens = _get("cachedWriteTokens", "cached_write_tokens")

        if all(
            value is None
            for value in (
                input_tokens,
                output_tokens,
                total_tokens,
                thought_tokens,
                cached_read_tokens,
                cached_write_tokens,
            )
        ):
            return None

        resolved_input = input_tokens or 0
        resolved_output = output_tokens or 0
        resolved_total = (
            total_tokens
            if total_tokens is not None
            else resolved_input + resolved_output
        )
        return cls(
            input_tokens=resolved_input,
            output_tokens=resolved_output,
            total_tokens=resolved_total,
            thought_tokens=thought_tokens,
            cached_read_tokens=cached_read_tokens,
            cached_write_tokens=cached_write_tokens,
        )


class RunTraceEvent(BaseModel):
    """Timestamped event captured in a run trace timeline."""

    seq: int = Field(ge=1)
    timestamp: datetime = Field(default_factory=utc_now)
    elapsed_ms: int = Field(default=0, ge=0)
    type: AgentEventType
    text: str | None = None
    tool_name: str | None = None
    tool_input: dict[str, Any] | None = None
    tool_output: str | None = None
    is_error: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)


class RunToolCall(BaseModel):
    """Tool call summary derived from a run's trace events."""

    tool_call_id: str | None = None
    tool_name: str | None = None
    tool_kind: str | None = None
    title: str | None = None
    status: str | None = None
    input: dict[str, Any] | None = None
    output: str | None = None
    started_at: datetime
    ended_at: datetime | None = None
    duration_ms: int | None = None
    is_error: bool = False
    denied: bool = False


class RunRecord(BaseModel):
    """Persisted trace and outcome for one agent run."""

    run_id: str = Field(min_length=1)
    thread_id: str = Field(min_length=1)
    agent: str = Field(min_length=1)
    workspace: str = Field(min_length=1)
    prompt: str = ""
    started_at: datetime = Field(default_factory=utc_now)
    completed_at: datetime | None = None
    duration_ms: int = Field(default=0, ge=0)
    outcome: RunOutcome = RunOutcome.RUNNING
    stop_reason: str | None = None
    error: str | None = None
    token_usage: TokenUsage | None = None
    events: list[RunTraceEvent] = Field(default_factory=list)
    tool_calls: list[RunToolCall] = Field(default_factory=list)


class RunSummary(BaseModel):
    """Compact run row for the Runs page and list endpoint."""

    run_id: str
    thread_id: str
    agent: str
    started_at: datetime
    completed_at: datetime | None = None
    duration_ms: int = Field(default=0, ge=0)
    outcome: RunOutcome
    stop_reason: str | None = None
    error: str | None = None
    event_count: int = Field(default=0, ge=0)
    tool_call_count: int = Field(default=0, ge=0)
    token_usage: TokenUsage | None = None

    @classmethod
    def from_record(cls, record: RunRecord) -> "RunSummary":
        return cls(
            run_id=record.run_id,
            thread_id=record.thread_id,
            agent=record.agent,
            started_at=record.started_at,
            completed_at=record.completed_at,
            duration_ms=record.duration_ms,
            outcome=record.outcome,
            stop_reason=record.stop_reason,
            error=record.error,
            event_count=len(record.events),
            tool_call_count=len(record.tool_calls),
            token_usage=record.token_usage,
        )
