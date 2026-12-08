from datetime import datetime, timezone
from enum import StrEnum
from uuid import uuid4

from pydantic import BaseModel, Field


def utc_now() -> datetime:
    """Return the current timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


class ThreadStatus(StrEnum):
    """Execution lifecycle status of a thread."""

    IDLE = "idle"
    RUNNING = "running"
    STOPPED = "stopped"
    ERROR = "error"


class AgentSettings(BaseModel):
    """Per-thread settings passed to the selected CLI agent adapter."""

    model: str | None = None
    timeout_seconds: int = Field(default=600, ge=1, le=3600)
    extra_args: list[str] = Field(default_factory=list)


class Thread(BaseModel):
    """Conversation thread bound to a workspace folder and an agent."""

    id: str = Field(default_factory=lambda: uuid4().hex)
    title: str = Field(default="New thread", min_length=1, max_length=200)
    agent: str = Field(default="fake", min_length=1)
    workspace: str = Field(default=".", min_length=1)
    status: ThreadStatus = ThreadStatus.IDLE
    settings: AgentSettings = Field(default_factory=AgentSettings)
    active_run_id: str | None = None
    last_error: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
