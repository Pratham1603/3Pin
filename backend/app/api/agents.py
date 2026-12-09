from fastapi import APIRouter, Request

from backend.app.agents import AgentInfo, AgentRegistry

router = APIRouter(tags=["agents"])


@router.get("/agents", response_model=list[AgentInfo])
async def list_agents(request: Request) -> list[AgentInfo]:
    """Return all registered coding-agent adapters and their capabilities."""
    registry: AgentRegistry = request.app.state.agent_registry
    return registry.list_agents()
