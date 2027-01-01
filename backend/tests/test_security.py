from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from backend.app.agents import AgentRegistry, FakeAdapter
from backend.app.config import Settings
from backend.app.main import create_app


def _build_app(tmp_path: Path, **settings_kwargs: object):
    registry = AgentRegistry()
    registry.register(FakeAdapter)
    settings = Settings(
        _env_file=None,
        allowed_workspace_roots=[str(tmp_path)],
        data_dir=str(tmp_path / "data"),
        **settings_kwargs,
    )
    return create_app(settings, registry=registry)


def _client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1:8000",
    )


def test_dev_origins_parse_loopback_only_and_reject_unsafe_values() -> None:
    """Only exact http(s) loopback origins without paths are accepted."""
    settings = Settings(
        _env_file=None,
        dev_origins="http://127.0.0.1:5173, http://localhost:5173/, http://[::1]:5173",
    )
    assert settings.dev_origins == [
        "http://127.0.0.1:5173",
        "http://localhost:5173",
        "http://[::1]:5173",
    ]
    assert Settings(
        _env_file=None, dev_origins='["http://127.0.0.1:5173"]'
    ).dev_origins == ["http://127.0.0.1:5173"]
    assert Settings(_env_file=None, dev_origins="").dev_origins == []

    for bad in (
        "http://evil.example:5173",
        "http://127.0.0.1:5173/app",
        "http://127.0.0.1:5173?x=1",
        "http://user:pass@127.0.0.1:5173",
        "ftp://127.0.0.1:5173",
        "not-a-url",
    ):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, dev_origins=bad)


def test_bootstrap_and_heartbeat_settings_aliases_and_masking() -> None:
    """Bootstrap codes are masked, blank values disable them, and heartbeat is bounded."""
    settings = Settings(
        _env_file=None,
        THREE_PIN_BOOTSTRAP_CODE="one-time-code",
        THREE_PIN_SSE_HEARTBEAT_SECONDS="2.5",
        THREE_PIN_FRONTEND_DIST="  /tmp/frontend-dist  ",
    )
    assert settings.bootstrap_code is not None
    assert settings.bootstrap_code.get_secret_value() == "one-time-code"
    assert "one-time-code" not in repr(settings)
    assert "one-time-code" not in str(settings)
    assert settings.sse_heartbeat_seconds == 2.5
    expected_dist = Path("/tmp/frontend-dist").resolve()
    assert settings.resolved_frontend_dist == expected_dist

    blank = Settings(_env_file=None, THREE_PIN_BOOTSTRAP_CODE="   ")
    assert blank.bootstrap_code is None
    with pytest.raises(ValidationError):
        Settings(_env_file=None, THREE_PIN_SSE_HEARTBEAT_SECONDS="0")


async def test_host_header_allowlist_and_security_headers(tmp_path: Path) -> None:
    """Host is restricted to loopback names on actual/settings ports with strict headers."""
    app = _build_app(tmp_path)
    async with app.router.lifespan_context(app), _client(app) as client:
        for host in ("127.0.0.1:8000", "localhost:8000", "[::1]:8000"):
            response = await client.get("/health", headers={"Host": host})
            assert response.status_code == 200, host
            assert response.headers["X-Content-Type-Options"] == "nosniff"
            assert response.headers["X-Frame-Options"] == "DENY"
            assert response.headers["Referrer-Policy"] == "no-referrer"
            assert (
                response.headers["Cross-Origin-Resource-Policy"] == "same-origin"
            )
            assert "camera=()" in response.headers["Permissions-Policy"]
            csp = response.headers["Content-Security-Policy"]
            assert "default-src 'self'" in csp
            assert "object-src 'none'" in csp
            assert "frame-ancestors 'none'" in csp
            assert "unsafe-inline" not in csp

        for host in (
            "evil.example:8000",
            "127.0.0.1:9999",
            "127.0.0.1",
            "localhost",
            "127.0.0.1:8000,evil.example",
            "user@127.0.0.1:8000",
            "127.0.0.1:8000?evil",
            "127.0.0.1:8000#evil",
        ):
            rejected = await client.get("/health", headers={"Host": host})
            assert rejected.status_code == 400, host
            assert rejected.headers["Cache-Control"] == "no-store"
            assert rejected.json() == {"detail": "Invalid Host header."}

        api = await client.get("/api/agents")
        assert api.status_code == 200
        assert api.headers["Cache-Control"] == "no-store"


async def test_origin_allowlist_and_cors_preflight(tmp_path: Path) -> None:
    """Origin is exact-matched; preflight allows only configured dev origins/methods/headers."""
    app = _build_app(tmp_path, dev_origins="http://127.0.0.1:5173")
    async with app.router.lifespan_context(app), _client(app) as client:
        same_origin = await client.get(
            "/health", headers={"Origin": "http://127.0.0.1:8000"}
        )
        assert same_origin.status_code == 200
        assert (
            same_origin.headers["Access-Control-Allow-Origin"]
            == "http://127.0.0.1:8000"
        )
        assert same_origin.headers["Access-Control-Allow-Credentials"] == "true"
        assert "Origin" in same_origin.headers["Vary"]

        dev_origin = await client.get(
            "/health", headers={"Origin": "http://127.0.0.1:5173"}
        )
        assert dev_origin.status_code == 200
        assert (
            dev_origin.headers["Access-Control-Allow-Origin"]
            == "http://127.0.0.1:5173"
        )

        for origin in (
            "http://evil.example",
            "http://127.0.0.1:5174",
            "null",
            "http://localhost:5173",
        ):
            rejected = await client.get("/health", headers={"Origin": origin})
            assert rejected.status_code == 403, origin
            assert rejected.headers["Cache-Control"] == "no-store"

        preflight = await client.options(
            "/api/threads",
            headers={
                "Origin": "http://127.0.0.1:5173",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization, content-type",
            },
        )
        assert preflight.status_code == 204
        assert (
            preflight.headers["Access-Control-Allow-Origin"]
            == "http://127.0.0.1:5173"
        )
        assert preflight.headers["Access-Control-Allow-Methods"] == (
            "GET,POST,PUT,PATCH,DELETE,OPTIONS"
        )
        assert preflight.headers["Access-Control-Allow-Headers"] == (
            "Authorization,Content-Type,Last-Event-ID"
        )
        assert preflight.headers["Access-Control-Allow-Credentials"] == "true"

        bad_method = await client.options(
            "/api/threads",
            headers={
                "Origin": "http://127.0.0.1:5173",
                "Access-Control-Request-Method": "TRACE",
            },
        )
        assert bad_method.status_code == 403

        bad_header = await client.options(
            "/api/threads",
            headers={
                "Origin": "http://127.0.0.1:5173",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "x-evil",
            },
        )
        assert bad_header.status_code == 403

        bad_preflight_origin = await client.options(
            "/api/threads",
            headers={
                "Origin": "http://evil.example",
                "Access-Control-Request-Method": "POST",
            },
        )
        assert bad_preflight_origin.status_code == 403

        # A configured dev origin is allowed for direct CORS writes as same-site.
        dev_write = await client.post(
            "/api/session",
            json={"code": "anything"},
            headers={
                "Origin": "http://127.0.0.1:5173",
                "Sec-Fetch-Site": "same-site",
            },
        )
        assert dev_write.status_code == 200
        assert (
            dev_write.headers["Access-Control-Allow-Origin"]
            == "http://127.0.0.1:5173"
        )


async def test_state_changing_requests_require_origin_for_cookie_auth(
    tmp_path: Path,
) -> None:
    """Cookie-bearing writes require an allowed Origin and same-origin fetch metadata."""
    app = _build_app(tmp_path)
    session_cookie = {"Cookie": "three_pin_session=opaque-session"}
    async with app.router.lifespan_context(app), _client(app) as client:
        missing_origin = await client.delete("/api/session", headers=session_cookie)
        assert missing_origin.status_code == 403
        assert "Origin header is required" in missing_origin.json()["detail"]

        allowed = await client.delete(
            "/api/session",
            headers={**session_cookie, "Origin": "http://127.0.0.1:8000"},
        )
        assert allowed.status_code == 204

        cross_site = await client.post(
            "/api/threads",
            json={"workspace": str(tmp_path)},
            headers={
                **session_cookie,
                "Origin": "http://127.0.0.1:8000",
                "Sec-Fetch-Site": "cross-site",
            },
        )
        assert cross_site.status_code == 403
        assert "Cross-site request" in cross_site.json()["detail"]

        cross_site_get = await client.post(
            "/api/threads",
            json={"workspace": str(tmp_path)},
            headers={
                "Origin": "http://127.0.0.1:8000",
                "Sec-Fetch-Site": "cross-site",
            },
        )
        assert cross_site_get.status_code == 403

        same_origin = await client.post(
            "/api/threads",
            json={"workspace": str(tmp_path)},
            headers={
                **session_cookie,
                "Origin": "http://127.0.0.1:8000",
                "Sec-Fetch-Site": "same-origin",
            },
        )
        assert same_origin.status_code == 201
