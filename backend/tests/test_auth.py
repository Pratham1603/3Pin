from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from backend.app.agents import AgentRegistry, FakeAdapter
from backend.app.config import Settings
from backend.app.main import create_app
from backend.tests.test_api import _InMemoryDatabase, _InMemoryRedisStreams


def _build_auth_app(tmp_path: Path, api_token: str | None = None):
    registry = AgentRegistry()
    registry.register(FakeAdapter)
    settings = Settings(
        _env_file=None,
        allowed_workspace_roots=[str(tmp_path)],
        api_token=api_token,
    )
    app = create_app(
        settings,
        registry=registry,
        mongo_db=_InMemoryDatabase(),
        redis_client=_InMemoryRedisStreams(),
    )
    app.state.mongo_client = None
    return app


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
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client,
    ):
        assert (await client.get("/agents")).status_code == 200
        assert (await client.get("/threads")).status_code == 200
        assert (await client.get("/docs")).status_code == 200
        assert (await client.get("/redoc")).status_code == 200
        assert (await client.get("/openapi.json")).status_code == 200


async def test_auth_enforces_bearer_token_when_configured(tmp_path: Path) -> None:
    """Verify /agents and /threads require valid Bearer token while /health stays open."""
    app = _build_auth_app(tmp_path, api_token="my-secret-token")
    with (
        patch("backend.app.api.health.ping_mongo", new=AsyncMock(return_value=True)),
        patch("backend.app.api.health.ping_redis", new=AsyncMock(return_value=True)),
    ):
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client,
        ):
            health = await client.get("/health")
            assert health.status_code == 200

            assert (await client.get("/agents")).status_code == 401
            assert (await client.get("/threads")).status_code == 401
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
            assert (await client.get("/docs", headers=headers)).status_code == 200
            assert (await client.get("/redoc", headers=headers)).status_code == 200
            assert (await client.get("/openapi.json", headers=headers)).status_code == 200
            created = await client.post(
                "/threads",
                json={"agent": "fake", "workspace": str(tmp_path)},
                headers=headers,
            )
            assert created.status_code == 201
