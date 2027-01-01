from pathlib import Path

import httpx

from backend.app.agents import AgentRegistry, FakeAdapter
from backend.app.config import Settings
from backend.app.main import create_app


def _build_app(tmp_path: Path, frontend_dist: Path | None):
    registry = AgentRegistry()
    registry.register(FakeAdapter)
    settings = Settings(
        _env_file=None,
        allowed_workspace_roots=[str(tmp_path)],
        data_dir=str(tmp_path / "data"),
        frontend_dist_dir=str(frontend_dist) if frontend_dist is not None else None,
    )
    return create_app(settings, registry=registry)


def _make_dist(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_text(
        "<!doctype html><html><body><div id=\"root\"></div>"
        "<script type=\"module\" src=\"/app/assets/index-abc.js\"></script></body></html>",
        encoding="utf-8",
    )
    (assets / "index-abc.js").write_text("console.log('3pin');", encoding="utf-8")
    return dist


def _client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1:8000",
    )


async def test_built_spa_serving_redirects_fallbacks_and_cache_headers(
    tmp_path: Path,
) -> None:
    """The SPA is served under /app with history fallback and hashed-asset caching."""
    dist = _make_dist(tmp_path)
    app = _build_app(tmp_path, dist)
    async with app.router.lifespan_context(app), _client(app) as client:
        root = await client.get("/", follow_redirects=False)
        assert root.status_code == 307
        assert root.headers["location"] == "/app/"
        assert root.headers["cache-control"] == "no-store"

        bare_app = await client.get("/app", follow_redirects=False)
        assert bare_app.status_code == 307
        assert bare_app.headers["location"] == "/app/"

        index = await client.get("/app/")
        assert index.status_code == 200
        assert index.headers["content-type"].startswith("text/html")
        assert index.headers["cache-control"] == "no-store"
        assert "default-src 'self'" in index.headers["content-security-policy"]
        assert index.headers["x-frame-options"] == "DENY"
        assert "/app/assets/index-abc.js" in index.text

        deep_link = await client.get("/app/threads/abc")
        assert deep_link.status_code == 200
        assert "id=\"root\"" in deep_link.text
        assert deep_link.headers["cache-control"] == "no-store"

        asset = await client.get("/app/assets/index-abc.js")
        assert asset.status_code == 200
        assert "3pin" in asset.text
        assert "javascript" in asset.headers["content-type"]
        assert (
            asset.headers["cache-control"]
            == "public, max-age=31536000, immutable"
        )

        missing_asset = await client.get("/app/assets/missing.js")
        assert missing_asset.status_code == 404
        assert missing_asset.headers["cache-control"] == "no-store"
        assert missing_asset.headers["x-content-type-options"] == "nosniff"

        missing_file = await client.get("/app/missing.png")
        assert missing_file.status_code == 404
        assert missing_file.headers["cache-control"] == "no-store"

        # API routes are unaffected by the SPA mount and stay canonical.
        api = await client.get("/api/agents")
        assert api.status_code == 200
        assert api.headers["content-type"].startswith("application/json")


async def test_missing_frontend_build_returns_service_unavailable(
    tmp_path: Path,
) -> None:
    """Without a built index.html, /app returns a clear 503 while / redirects there."""
    app = _build_app(tmp_path, tmp_path / "missing-dist")
    async with app.router.lifespan_context(app), _client(app) as client:
        root = await client.get("/", follow_redirects=False)
        assert root.status_code == 307
        assert root.headers["location"] == "/app/"

        for path in ("/app", "/app/", "/app/threads", "/app/assets/index.js"):
            response = await client.get(path, follow_redirects=False)
            assert response.status_code == 503, path
            assert response.headers["cache-control"] == "no-store"
            assert "Frontend is not built" in response.json()["detail"]


def test_openapi_schema_lists_canonical_routes_only(tmp_path: Path) -> None:
    """Legacy aliases and SPA routes stay hidden; canonical /api and /health remain."""
    app = _build_app(tmp_path, tmp_path / "missing-dist")
    schema = app.openapi()
    paths = set(schema["paths"])
    assert "/health" in paths
    assert "/api/threads/{thread_id}/events/stream" in paths
    assert "/api/session" in paths
    assert all(
        path == "/health" or path.startswith("/api/") for path in paths
    )
    assert "/threads" not in paths
    assert "/config" not in paths
    assert "/app/{full_path}" not in paths
    assert "get" in schema["paths"]["/api/threads/{thread_id}/events/stream"]
