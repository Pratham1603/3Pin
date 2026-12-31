from collections.abc import Callable
from dataclasses import dataclass

from pydantic import BaseModel

from backend.app.agents.acp_adapter import AcpAdapter, AcpAgentConfig
from backend.app.agents.base import AgentAdapter, AgentCapabilities
from backend.app.agents.fake import FakeAdapter


class UnknownAgentError(KeyError):
    """Raised when an adapter name is not found in the registry."""


class AgentInfo(BaseModel):
    """Metadata describing a registered agent adapter."""

    name: str
    display_name: str
    capabilities: AgentCapabilities
    available: bool = True


@dataclass(frozen=True)
class _AgentEntry:
    """Internal registry entry binding metadata to an adapter factory."""

    name: str
    display_name: str
    capabilities: AgentCapabilities
    factory: Callable[[], AgentAdapter]
    available: bool = True
    acp_config: AcpAgentConfig | None = None


class AgentRegistry:
    """Registry mapping agent names to adapter factories and capabilities."""

    def __init__(self) -> None:
        self._entries: dict[str, _AgentEntry] = {}

    def register(self, adapter_cls: type[AgentAdapter], *, available: bool = True) -> None:
        """Register an AgentAdapter subclass under its unique name."""
        self._entries[adapter_cls.name] = _AgentEntry(
            name=adapter_cls.name,
            display_name=adapter_cls.display_name,
            capabilities=adapter_cls.capabilities,
            factory=adapter_cls,
            available=available,
        )

    def register_acp(self, config: AcpAgentConfig, *, available: bool = True) -> None:
        """Register an ACP-compatible CLI agent configured via AcpAgentConfig."""
        self._entries[config.id] = _AgentEntry(
            name=config.id,
            display_name=config.display_name,
            capabilities=config.capabilities,
            factory=lambda cfg=config: AcpAdapter(cfg),
            available=available,
            acp_config=config,
        )

    def get(self, name: str) -> AgentInfo:
        """Return metadata for a registered agent, or raise UnknownAgentError."""
        entry = self._entries.get(name)
        if entry is None:
            raise UnknownAgentError(f"Unknown agent: {name}")
        return AgentInfo(
            name=entry.name,
            display_name=entry.display_name,
            capabilities=entry.capabilities,
            available=entry.available,
        )

    def get_acp_config(self, name: str) -> AcpAgentConfig | None:
        """Return the AcpAgentConfig for a registered ACP agent, or None."""
        entry = self._entries.get(name)
        if entry is None:
            raise UnknownAgentError(f"Unknown agent: {name}")
        return entry.acp_config

    def validate_name(self, name: str) -> str:
        """Validate that `name` exists in the registry and return it."""
        self.get(name)
        return name

    def create(self, name: str) -> AgentAdapter:
        """Instantiate a fresh adapter for the given agent name."""
        entry = self._entries.get(name)
        if entry is None:
            raise UnknownAgentError(f"Unknown agent: {name}")
        return entry.factory()

    def list_agents(self) -> list[AgentInfo]:
        """Return metadata for all registered adapters."""
        return [
            AgentInfo(
                name=entry.name,
                display_name=entry.display_name,
                capabilities=entry.capabilities,
                available=entry.available,
            )
            for entry in self._entries.values()
        ]


def create_default_registry() -> AgentRegistry:
    """Create the default registry populated with built-in adapters."""
    registry = AgentRegistry()
    registry.register(FakeAdapter)
    registry.register_acp(
        AcpAgentConfig(
            id="opencode",
            display_name="OpenCode",
            command="opencode",
            args=["acp"],
            env={"OPENCODE_PERMISSION": '{"edit":"ask","bash":"ask"}'},
            capabilities=AgentCapabilities(
                supports_streaming=True,
                supports_stop=True,
                supports_approvals=True,
                supports_model_selection=True,
                supports_resume=True,
            ),
        )
    )
    registry.register_acp(
        AcpAgentConfig(
            id="antigravity",
            display_name="Antigravity CLI",
            command="agy",
            args=["acp", "--process-per-session"],
            capabilities=AgentCapabilities(
                supports_streaming=True,
                supports_stop=True,
                supports_approvals=True,
                supports_model_selection=False,
                supports_resume=False,
            ),
        )
    )
    return registry
