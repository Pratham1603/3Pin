from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field

from backend.app.models.thread import utc_now


class MessageRole(StrEnum):
    """Author role for a persisted conversation message."""

    USER = "user"
    ASSISTANT = "assistant"
    SYSTEM = "system"


class Message(BaseModel):
    """Persisted user or assistant message belonging to a thread."""

    id: str = Field(default_factory=lambda: uuid4().hex)
    thread_id: str = Field(min_length=1)
    role: MessageRole
    content: str
    agent: str | None = None
    run_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utc_now)
