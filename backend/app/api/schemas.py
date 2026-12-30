from typing import Literal

from pydantic import BaseModel, Field

from backend.app.models import AgentEvent, AgentSettings, Message, Thread


class CreateThreadRequest(BaseModel):
    """Request payload to create a new conversation thread."""

    title: str = Field(default="New thread", min_length=1, max_length=200)
    agent: str = Field(default="fake", min_length=1)
    workspace: str = Field(default=".", min_length=1)
    settings: AgentSettings = Field(default_factory=AgentSettings)


class UpdateThreadRequest(BaseModel):
    """Request payload to update thread configuration while idle."""

    title: str | None = Field(default=None, min_length=1, max_length=200)
    agent: str | None = Field(default=None, min_length=1)
    workspace: str | None = Field(default=None, min_length=1)
    settings: AgentSettings | None = None


class ThreadDetailResponse(Thread):
    """Thread metadata combined with its persisted message history."""

    messages: list[Message] = Field(default_factory=list)


class ModelOption(BaseModel):
    """Selectable model returned by an agent session."""

    value: str
    name: str


class AgentReadinessStatus(BaseModel):
    """Installed, sign-in guidance, and works status for one registered agent."""

    name: str
    display_name: str
    installed: bool
    version: str | None = None
    install_error: str | None = None
    logged_in: bool | None = None
    login_hint: str
    works: Literal["not_tested"] = "not_tested"


class CreateMessageRequest(BaseModel):
    """Request payload to post a user prompt and trigger an agent run."""

    content: str = Field(min_length=1)


class RunStartedResponse(BaseModel):
    """Response returned with HTTP 202 when an agent run begins."""

    thread_id: str
    run_id: str
    message: Message


class EventListResponse(BaseModel):
    """Response containing stored events after a given opaque cursor."""

    thread_id: str
    events: list[AgentEvent]
    last_id: str | None = None


class GitDiffResponse(BaseModel):
    """Read-only git diff and bounded untracked text previews for a workspace."""

    is_git_repo: bool
    diff: str = ""
    untracked_files: list[str] = Field(default_factory=list)
    untracked_previews: dict[str, str] = Field(default_factory=dict)
    untracked_skipped: dict[str, str] = Field(default_factory=dict)
    truncated: bool = False


class ApprovalDecisionRequest(BaseModel):
    """Request payload to approve or decline a pending permission request."""

    request_id: str = Field(min_length=1)
    decision: Literal["approve", "decline"]


class ConfigResponse(BaseModel):
    """Current local setup state and allowed-folder warnings."""

    configured: bool
    allowed_workspace_roots: list[str] = Field(default_factory=list)
    worktree_root: str | None = None
    broad_root_warnings: list[str] = Field(default_factory=list)


class UpdateConfigRequest(BaseModel):
    """Request payload to persist allowed folders from the first-run wizard."""

    allowed_workspace_roots: list[str] = Field(default_factory=list)
    worktree_root: str | None = None
    confirm_broad_roots: bool = False
