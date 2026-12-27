from types import SimpleNamespace
from typing import Any

import httpx

from backend.app.agents import create_default_registry
from backend.app.api import agents as agents_api
from backend.app.config import Settings
from backend.app.main import create_app


async def test_agent_status_checks_version_and_never_checks_auth(
    monkeypatch: Any,
) -> None:
    """Status reports CLI version and login guidance without running auth commands."""
    commands: list[tuple[list[str], dict[str, Any]]] = []

    def fake_run(command: list[str], **kwargs: Any) -> Any:
        commands.append((command, kwargs))
        return SimpleNamespace(returncode=0, stdout="OpenCode 1.19.6\n", stderr="")

    monkeypatch.setattr(
        agents_api.shutil,
        "which",
        lambda command: r"C:\Tools\opencode.cmd" if command == "opencode" else None,
    )
    monkeypatch.setattr(agents_api.subprocess, "run", fake_run)
    app = create_app(
        Settings(_env_file=None),
        registry=create_default_registry(),
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/agents/status")

    assert response.status_code == 200
    statuses = {item["name"]: item for item in response.json()}
    assert statuses["fake"]["installed"] is True
    assert statuses["fake"]["logged_in"] is True
    assert statuses["fake"]["works"] == "not_tested"
    assert statuses["opencode"]["installed"] is True
    assert statuses["opencode"]["version"] == "OpenCode 1.19.6"
    assert statuses["opencode"]["logged_in"] is None
    assert "opencode auth login" in statuses["opencode"]["login_hint"]
    assert commands == [
        (
            [r"C:\Tools\opencode.cmd", "--version"],
            {
                "capture_output": True,
                "text": True,
                "timeout": 15,
                "check": False,
                "shell": False,
            },
        )
    ]


async def test_agent_status_reports_missing_cli(monkeypatch: Any) -> None:
    """A missing executable produces a clear Installed check failure."""
    monkeypatch.setattr(agents_api.shutil, "which", lambda _command: None)
    app = create_app(
        Settings(_env_file=None),
        registry=create_default_registry(),
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/agents/status")

    assert response.status_code == 200
    opencode = next(item for item in response.json() if item["name"] == "opencode")
    assert opencode["installed"] is False
    assert opencode["version"] is None
    assert opencode["install_error"] == "opencode was not found on PATH."


async def test_agent_status_reports_version_timeout(monkeypatch: Any) -> None:
    """A hung --version process is bounded and reported as an install check error."""
    monkeypatch.setattr(
        agents_api.shutil, "which", lambda _command: r"C:\Tools\opencode.cmd"
    )

    def timeout_run(*_args: Any, **_kwargs: Any) -> Any:
        raise agents_api.subprocess.TimeoutExpired("opencode --version", 15)

    monkeypatch.setattr(agents_api.subprocess, "run", timeout_run)
    app = create_app(
        Settings(_env_file=None),
        registry=create_default_registry(),
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/agents/status")

    assert response.status_code == 200
    opencode = next(item for item in response.json() if item["name"] == "opencode")
    assert opencode["installed"] is False
    assert opencode["install_error"] == "Version check timed out after 15 seconds."
