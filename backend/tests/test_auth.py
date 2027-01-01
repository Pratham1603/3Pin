from pathlib import Path

import httpx

from backend.app.agents import AgentRegistry, FakeAdapter
from backend.app.config import Settings
from backend.app.main import create_app


def _build_auth_app(tmp_path: Path, api_token: str | None = None):
    registry = AgentRegistry()
    registry.register(FakeAdapter)
    settings = Settings(
        _env_file=None,
        allowed_workspace_roots=[str(tmp_path)],
        data_dir=str(tmp_path / "data"),
        api_token=api_token,
    )
    return create_app(settings, registry=registry)


def test_settings_masks_api_token_and_treats_blank_as_none() -> None:
    """Verify API_TOKEN is masked in repr and empty values disable auth."""
    s_blank = Settings(_env_file=None, api_token="   ")
    assert s_blank.api_token is None

    s_secret = Settings(_env_file=None, api_token="super-secret-value")
    assert s_secret.api_token is not None
    assert "super-secret-value" not in repr(s_secret)
    assert "super-secret-value" not in str(s_secret)


async def test_auth_disabled_by_default(tmp_path: Path) -> None:
    """Verify routes work without Authorization header when API_TOKEN is unset."""
    app = _build_auth_app(tmp_path, api_token=None)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
        ) as client,
    ):
        assert (await client.get("/agents")).status_code == 200
        assert (await client.get("/threads")).status_code == 200
        assert (await client.get("/runs")).status_code == 200
        assert (await client.get("/runs/missing/export")).status_code == 404
        assert (await client.get("/docs")).status_code == 200
        assert (await client.get("/redoc")).status_code == 200
        assert (await client.get("/openapi.json")).status_code == 200


async def test_auth_enforces_bearer_token_when_configured(tmp_path: Path) -> None:
    """Verify /agents and /threads require valid Bearer token while /health stays open."""
    app = _build_auth_app(tmp_path, api_token="my-secret-token")
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
        ) as client,
    ):
        health = await client.get("/health")
        assert health.status_code == 200

        assert (await client.get("/agents")).status_code == 401
        assert (await client.get("/threads")).status_code == 401
        assert (await client.get("/runs")).status_code == 401
        assert (await client.get("/runs/run-1")).status_code == 401
        assert (await client.get("/runs/run-1/export")).status_code == 401
        assert (await client.get("/docs")).status_code == 401
        assert (await client.get("/redoc")).status_code == 401
        assert (await client.get("/openapi.json")).status_code == 401
        assert (
            await client.get("/agents", headers={"Authorization": "Basic abc"})
        ).status_code == 401
        assert (
            await client.get("/agents", headers={"Authorization": "Bearer wrong"})
        ).status_code == 401

        headers = {"Authorization": "Bearer my-secret-token"}
        assert (await client.get("/agents", headers=headers)).status_code == 200
        assert (await client.get("/runs", headers=headers)).status_code == 200
        assert (await client.get("/docs", headers=headers)).status_code == 200
        assert (await client.get("/redoc", headers=headers)).status_code == 200
        assert (await client.get("/openapi.json", headers=headers)).status_code == 200
        created = await client.post(
            "/threads",
            json={"agent": "fake", "workspace": str(tmp_path)},
            headers=headers,
        )
        assert created.status_code == 201
