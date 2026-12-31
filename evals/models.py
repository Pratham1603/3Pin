from datetime import datetime
from enum import StrEnum
from uuid import uuid4

from pydantic import BaseModel, Field, model_validator

from backend.app.models import TokenUsage
from backend.app.models.thread import utc_now

# Small fixed allowlist for harness-run command_exit_code checks.
EVAL_COMMAND_ALLOWLIST: frozenset[str] = frozenset({"python", "python3", "pytest", "git"})


class EvalCheckType(StrEnum):
    """Supported harness-run check types."""

    FILE_EXISTS = "file_exists"
    FILE_CONTAINS = "file_contains"
    COMMAND_EXIT_CODE = "command_exit_code"


class EvalCheck(BaseModel):
    """One check evaluated inside the disposable eval repository."""

    type: EvalCheckType
    path: str | None = None
    contains: str | None = None
    command: list[str] | None = None
    expected_exit_code: int = 0
    timeout_seconds: float = Field(default=15.0, gt=0, le=120)

    @model_validator(mode="after")
    def validate_check_fields(self) -> "EvalCheck":
        if self.type in (EvalCheckType.FILE_EXISTS, EvalCheckType.FILE_CONTAINS):
            if not self.path or not self.path.strip():
                raise ValueError(f"{self.type.value} check requires a non-empty path")
        if self.type == EvalCheckType.FILE_CONTAINS:
            if not self.contains:
                raise ValueError("file_contains check requires non-empty contains text")
        if self.type == EvalCheckType.COMMAND_EXIT_CODE:
            if not self.command or not self.command[0]:
                raise ValueError("command_exit_code check requires a command argv list")
            if any(not isinstance(part, str) or not part for part in self.command):
                raise ValueError("command_exit_code argv entries must be non-empty strings")
            if self.command[0] not in EVAL_COMMAND_ALLOWLIST:
                allowed = ", ".join(sorted(EVAL_COMMAND_ALLOWLIST))
                raise ValueError(
                    f"command_exit_code executable must be one of: {allowed}"
                )
        return self


class EvalTask(BaseModel):
    """Task definition loaded from evals/tasks/<task-id>/task.json."""

    id: str = Field(min_length=1, pattern=r"^[a-z0-9][a-z0-9-]*$")
    title: str = Field(min_length=1)
    description: str = ""
    prompt: str = Field(min_length=1)
    allowed_commands: list[str] = Field(default_factory=list)
    checks: list[EvalCheck] = Field(min_length=1)
    timeout_seconds: float = Field(default=180.0, gt=0, le=3600)

    @model_validator(mode="after")
    def validate_allowed_commands(self) -> "EvalTask":
        if any(not command.strip() for command in self.allowed_commands):
            raise ValueError("allowed_commands entries must be non-empty")
        return self


class EvalCheckResult(BaseModel):
    """Outcome of one harness-run check."""

    type: EvalCheckType
    passed: bool
    detail: str = ""


class EvalOutcome(StrEnum):
    """Terminal outcome for an eval agent run."""

    COMPLETED = "completed"
    STOPPED = "stopped"
    ERROR = "error"


class EvalRunResult(BaseModel):
    """Persisted comparison result for one task/agent eval run."""

    result_id: str = Field(default_factory=lambda: uuid4().hex)
    task_id: str = Field(min_length=1)
    agent: str = Field(min_length=1)
    passed: bool
    outcome: EvalOutcome
    started_at: datetime = Field(default_factory=utc_now)
    completed_at: datetime = Field(default_factory=utc_now)
    duration_ms: int = Field(default=0, ge=0)
    tool_call_count: int = Field(default=0, ge=0)
    token_usage: TokenUsage | None = None
    stop_reason: str | None = None
    error: str | None = None
    checks: list[EvalCheckResult] = Field(default_factory=list)
