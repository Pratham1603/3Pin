from pathlib import Path

import httpx
import pytest

from backend.app.agents import AgentRegistry, FakeAdapter
from backend.app.api import auth as auth_module
from backend.app.api.auth import (
    SESSION_COOKIE_NAME,
    SESSION_TTL_SECONDS,
    SessionStore,
)
from backend.app.config import Settings
from backend.app.main import create_app

ORIGIN = "http://127.0.0.1:8000"


def _build_app(
    tmp_path: Path,
    *,
    api_token: str | None = "api-secret",
    bootstrap_code: str | None = "bootstrap-secret",
):
    registry = AgentRegistry()
    registry.register(FakeAdapter)
    settings = Settings(
        _env_file=None,
        allowed_workspace_roots=[str(tmp_path)],
        data_dir=str(tmp_path / "data"),
        api_token=api_token,
        bootstrap_code=bootstrap_code,
    )
    return create_app(settings, registry=registry)


def _client(app, **kwargs: object) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=ORIGIN,
        **kwargs,
    )


async def test_bootstrap_code_exchanges_once_for_httponly_cookie(
    tmp_path: Path,
) -> None:
    """A valid bootstrap code creates a strict cookie once and unlocks the API."""
    app = _build_app(tmp_path)
    async with app.router.lifespan_context(app), _client(app) as client:
        wrong = await client.post(
            "/api/session",
            json={"code": "wrong-code"},
            headers={"Origin": ORIGIN},
        )
        assert wrong.status_code == 401
        assert SESSION_COOKIE_NAME not in wrong.cookies

        exchanged = await client.post(
            "/api/session",
            json={"code": "bootstrap-secret"},
            headers={"Origin": ORIGIN},
        )
        assert exchanged.status_code == 200
        assert exchanged.json() == {"authenticated": True}
        assert exchanged.headers["Cache-Control"] == "no-store"
        set_cookie = exchanged.headers["Set-Cookie"]
        lowered = set_cookie.lower()
        assert f"{SESSION_COOKIE_NAME}=" in set_cookie
        assert "httponly" in lowered
        assert "samesite=strict" in lowered
        assert "path=/" in lowered
        assert f"max-age={SESSION_TTL_SECONDS}" in lowered
        assert "secure" not in lowered
        session_id = exchanged.cookies[SESSION_COOKIE_NAME]
        assert session_id

        assert (await client.get("/api/agents")).status_code == 200
        # Legacy Streamlit aliases also accept the same cookie.
        assert (await client.get("/agents")).status_code == 200

        replay = await client.post(
            "/api/session",
            json={"code": "bootstrap-secret"},
            headers={"Origin": ORIGIN},
        )
        assert replay.status_code == 401
        assert "bootstrap code" in replay.json()["detail"].lower()


async def test_bearer_token_exchanges_for_session_cookie(tmp_path: Path) -> None:
    """The manual connect flow exchanges a Bearer token for the same session cookie."""
    app = _build_app(tmp_path)
    async with app.router.lifespan_context(app), _client(app) as client:
        invalid = await client.post(
            "/api/session",
            headers={"Authorization": "Bearer wrong", "Origin": ORIGIN},
        )
        assert invalid.status_code == 401
        assert SESSION_COOKIE_NAME not in invalid.cookies

        exchanged = await client.post(
            "/api/session",
            headers={
                "Authorization": "Bearer api-secret",
                "Origin": ORIGIN,
            },
        )
        assert exchanged.status_code == 200
        assert exchanged.json() == {"authenticated": True}
        assert SESSION_COOKIE_NAME in exchanged.cookies
        assert (await client.get("/api/agents")).status_code == 200


async def test_session_cookie_auth_and_revocation(tmp_path: Path) -> None:
    """Cookie auth works without Bearer, rejects wrong IDs, and logout revokes server-side."""
    app = _build_app(tmp_path)
    async with app.router.lifespan_context(app), _client(app) as client:
        exchanged = await client.post(
            "/api/session",
            json={"code": "bootstrap-secret"},
            headers={"Origin": ORIGIN},
        )
        assert exchanged.status_code == 200
        session_id = exchanged.cookies[SESSION_COOKIE_NAME]

        # A fresh client with only the cookie authenticates protected routes.
        async with _client(app) as cookie_client:
            cookie_client.cookies.set(SESSION_COOKIE_NAME, session_id)
            assert (await cookie_client.get("/api/config")).status_code == 200
            assert (
                await cookie_client.get(
                    "/api/config",
                    headers={"Authorization": "Bearer wrong"},
                )
            ).status_code == 401

        async with _client(app) as fake_client:
            fake_client.cookies.set(SESSION_COOKIE_NAME, "not-a-session")
            assert (await fake_client.get("/api/agents")).status_code == 401

        async with _client(app) as missing_origin_client:
            missing_origin_client.cookies.set(SESSION_COOKIE_NAME, session_id)
            missing_origin = await missing_origin_client.delete("/api/session")
            assert missing_origin.status_code == 403

        logout = await client.delete(
            "/api/session",
            headers={"Origin": ORIGIN},
        )
        assert logout.status_code == 204
        assert "max-age=0" in logout.headers["Set-Cookie"].lower()

        async with _client(app) as stale_client:
            stale_client.cookies.set(SESSION_COOKIE_NAME, session_id)
            assert (await stale_client.get("/api/agents")).status_code == 401


async def test_auth_disabled_session_exchange_does_not_set_cookie(
    tmp_path: Path,
) -> None:
    """Without API_TOKEN, the exchange endpoint reports authenticated without a cookie."""
    app = _build_app(tmp_path, api_token=None, bootstrap_code=None)
    async with app.router.lifespan_context(app), _client(app) as client:
        response = await client.post(
            "/api/session",
            json={"code": "anything"},
            headers={"Origin": ORIGIN},
        )
        assert response.status_code == 200
        assert response.json() == {"authenticated": True}
        assert SESSION_COOKIE_NAME not in response.cookies
        assert (await client.get("/api/agents")).status_code == 200


def test_session_store_expiry_and_bootstrap_one_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SessionStore expires sessions by TTL and consumes a matching bootstrap code once."""
    settings = Settings(
        _env_file=None,
        api_token="api-secret",
        bootstrap_code="bootstrap-secret",
    )
    store = SessionStore(settings)
    now = 1000.0
    monkeypatch.setattr(auth_module.time, "monotonic", lambda: now)

    session_id = store.issue_session()
    assert store.is_session_valid(session_id)
    now += SESSION_TTL_SECONDS + 1
    assert not store.is_session_valid(session_id)

    assert not store.consume_bootstrap("wrong")
    assert not store.consume_bootstrap(None)
    assert store.consume_bootstrap("bootstrap-secret")
    assert not store.consume_bootstrap("bootstrap-secret")
