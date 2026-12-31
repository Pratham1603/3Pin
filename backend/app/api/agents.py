import asyncio
import shutil
import subprocess

from fastapi import APIRouter, Request

from backend.app.agents import AgentInfo, AgentRegistry
from backend.app.api.schemas import AgentReadinessStatus

router = APIRouter(tags=["agents"])
VERSION_TIMEOUT_SECONDS = 15


@router.get("/agents", response_model=list[AgentInfo])
async def list_agents(request: Request) -> list[AgentInfo]:
    """Return all registered coding-agent adapters and their capabilities."""
    registry: AgentRegistry = request.app.state.agent_registry
    return registry.list_agents()


@router.get("/agents/status", response_model=list[AgentReadinessStatus])
async def list_agent_status(request: Request) -> list[AgentReadinessStatus]:
    """Check installed CLIs without running sign-in commands or storing credentials."""
    registry: AgentRegistry = request.app.state.agent_registry
    statuses: list[AgentReadinessStatus] = []
    for agent in registry.list_agents():
        config = registry.get_acp_config(agent.name)
        if config is None:
            statuses.append(
                AgentReadinessStatus(
                    name=agent.name,
                    display_name=agent.display_name,
                    installed=True,
                    version="Built in",
                    logged_in=True,
                    login_hint="No sign-in is required for the built-in agent.",
                )
            )
            continue

        executable = shutil.which(config.command)
        version: str | None = None
        install_error: str | None = None
        installed = False
        if executable is None:
            install_error = f"{config.command} was not found on PATH."
        else:
            try:
                result = await asyncio.to_thread(
                    subprocess.run,
                    [executable, "--version"],
                    capture_output=True,
                    text=True,
                    timeout=VERSION_TIMEOUT_SECONDS,
                    check=False,
                    shell=False,
                )
                output = (result.stdout or "").strip() or (result.stderr or "").strip()
                if result.returncode == 0 and output:
                    installed = True
                    version = output[:200]
                else:
                    install_error = (
                        output[:200] or "The version command returned no output."
                    )
            except subprocess.TimeoutExpired:
                install_error = (
                    f"Version check timed out after {VERSION_TIMEOUT_SECONDS} seconds."
                )
            except OSError as exc:
                install_error = f"Could not run the version check: {exc}"

        statuses.append(
            AgentReadinessStatus(
                name=agent.name,
                display_name=agent.display_name,
                installed=installed,
                version=version,
                install_error=install_error,
                logged_in=None,
                login_hint=(
                    "Sign-in status is not checked by 3PIN. "
                    + (
                        "If needed, run `opencode auth login` in your own terminal."
                        if agent.name == "opencode"
                        else "If needed, run `agy acp --login` in your own terminal."
                        if agent.name == "antigravity"
                        else "Follow this agent's own sign-in instructions in your terminal."
                    )
                ),
            )
        )
    return statuses
