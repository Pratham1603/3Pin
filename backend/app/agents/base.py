from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from typing import Literal

from pydantic import BaseModel

from backend.app.models import AgentEvent, AgentSettings


class AgentCapabilities(BaseModel):
    """Capabilities supported by a specific agent adapter."""

    supports_streaming: bool = True
    supports_stop: bool = True
    supports_approvals: bool = False
    supports_model_selection: bool = False
    supports_resume: bool = False


class AgentAdapter(ABC):
    """Shared interface for all coding-agent CLI adapters."""

    name: str
    display_name: str
    capabilities: AgentCapabilities

    @property
    def agent_session_id(self) -> str | None:
        """Return the persisted remote session ID, when the adapter has one."""
        return None

    @abstractmethod
    async def start(
        self,
        prompt: str,
        workspace: str,
        settings: AgentSettings,
        *,
        agent_session_id: str | None = None,
        thread_id: str = "default",
        run_id: str = "default",
    ) -> None:
        """Start an agent run for the given prompt and workspace."""

    @abstractmethod
    def stream_events(self) -> AsyncIterator[AgentEvent]:
        """Yield structured AgentEvent objects produced by the active run."""

    @abstractmethod
    async def stop(self) -> None:
        """Stop the active agent run cleanly."""

    async def get_model_options(self, workspace: str) -> list[dict[str, str]]:
        """Return the agent's available model choices for this workspace."""
        return []

    async def resolve_permission(
        self, request_id: str, decision: Literal["approve", "decline"]
    ) -> None:
        """Resolve a pending permission request (for adapters supporting approvals)."""
        raise NotImplementedError(f"{self.name} does not support interactive approvals")
