from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from backend.app.models.thread import utc_now


class AgentEventType(StrEnum):
    """Structured event types emitted by agent CLI adapters."""

    TEXT = "text"
    THOUGHT = "thought"
    TOOL_START = "tool_start"
    TOOL_END = "tool_end"
    PERMISSION_REQUEST = "permission_request"
    STATUS = "status"
    ERROR = "error"
    DONE = "done"


class AgentEvent(BaseModel):
    """Single live event produced during an agent run."""

    id: str | None = None
    thread_id: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    type: AgentEventType
    text: str | None = None
    tool_name: str | None = None
    tool_input: dict[str, Any] | None = None
    tool_output: str | None = None
    is_error: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)
    timestamp: datetime = Field(default_factory=utc_now)
