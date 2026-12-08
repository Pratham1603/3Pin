from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from backend.app.config import Settings
from backend.app.main import create_app


def test_settings_defaults() -> None:
    """Verify default settings bind safely to localhost."""
    settings = Settings(_env_file=None)
    assert settings.app_name == "AgentHub"
    assert settings.host == "127.0.0.1"
    assert settings.port == 8000
    assert settings.allowed_workspace_roots == ["."]


def test_settings_parses_comma_separated_roots() -> None:
    """Verify comma-separated workspace roots are split properly."""
    settings = Settings(_env_file=None, allowed_workspace_roots="., C:/code, /tmp/work")
    assert settings.allowed_workspace_roots == [".", "C:/code", "/tmp/work"]


def test_health_ok() -> None:
    """Verify /health returns 200 ok when MongoDB and Redis respond."""
    app = create_app(Settings(_env_file=None))
    with (
        patch("backend.app.api.health.ping_mongo", new=AsyncMock(return_value=True)),
        patch("backend.app.api.health.ping_redis", new=AsyncMock(return_value=True)),
        TestClient(app) as client,
    ):
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "mongo": "ok", "redis": "ok"}


def test_health_degraded_when_dependency_down() -> None:
    """Verify /health returns 503 degraded when a dependency ping fails."""
    app = create_app(Settings(_env_file=None))
    with (
        patch("backend.app.api.health.ping_mongo", new=AsyncMock(return_value=False)),
        patch("backend.app.api.health.ping_redis", new=AsyncMock(return_value=True)),
        TestClient(app) as client,
    ):
        response = client.get("/health")

    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "mongo": "error", "redis": "ok"}
