from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Literal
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


class PendingApproval(BaseModel):
    """Pending permission request awaiting a user Approve or Decline click."""

    request_id: str
    tool_call_id: str | None = None
    tool_kind: str | None = None
    title: str
    summary: str | None = None
    file_paths: list[str] = Field(default_factory=list)
    raw_details: dict[str, Any] = Field(default_factory=dict)
    options: list[dict[str, str]] = Field(default_factory=list)


class Thread(BaseModel):
    """Conversation thread bound to a workspace folder and an agent."""

    id: str = Field(default_factory=lambda: uuid4().hex)
    title: str = Field(default="New thread", min_length=1, max_length=200)
    agent: str = Field(default="fake", min_length=1)
    workspace: str = Field(default=".", min_length=1)
    source_workspace: str | None = None
    workspace_mode: Literal["shared", "worktree"] = "shared"
    workspace_notice: str | None = None
    worktree_path: str | None = None
    worktree_repo: str | None = None
    worktree_branch: str | None = None
    worktree_base_commit: str | None = None
    status: ThreadStatus = ThreadStatus.IDLE
    settings: AgentSettings = Field(default_factory=AgentSettings)
    active_run_id: str | None = None
    agent_session_id: str | None = None
    awaiting_approval: bool = False
    pending_approval: PendingApproval | None = None
    last_error: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
